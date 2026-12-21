"""Blind development replay only. No change to production policy or verified QA."""
import asyncio
from collections import Counter
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import sys
import tempfile
from time import perf_counter

from agent_memory.retrieval.evidence import SourceEvidence, SourceSpan
from agent_memory.retrieval.evidence_research_reader import (
    ExtractiveEvidenceReader, ResearchModelReply, SpanProposalReader,
)
from . import v8_slot_binding_probe as plan
from .v8_null_span_reader import READERS, runner
from . import v8_reader_delivery as src

CONTROL = "102e97200e885fd6ffe6c08dee8529d3c7065c82580c4410d7617a2a31986bbd"  # run 50718935088
MODELS = {**READERS, "small": plan.REVISION, "base": "7bcac572ce56db69c1ea7c8af255c5d7c9672fc2"}
LIMIT = 48


class LocatedSpan(SpanProposalReader):
    """Same input as the strict quote control. Only emit a uniquely located proposal."""
    render = staticmethod(ExtractiveEvidenceReader.render)


def load(path, revision):
    import torch
    from transformers import AutoModelForSeq2SeqLM, AutoTokenizer
    if (path / "revision").read_text().strip() != revision:
        raise ValueError("unexpected reader")
    torch.set_num_threads(2)
    tok = AutoTokenizer.from_pretrained(path, local_files_only=True)
    model = AutoModelForSeq2SeqLM.from_pretrained(
        path, local_files_only=True, use_safetensors=True).eval()

    def count(text):
        return len(tok(text, truncation=False).input_ids)

    def predict(prompt):
        ids = tok(prompt, truncation=False, return_tensors="pt").input_ids
        if not 0 < ids.size(1) <= plan.BUDGET:
            raise ValueError("input over budget")
        with torch.inference_mode():
            result = model.generate(ids, max_new_tokens=LIMIT, do_sample=False, num_beams=1)[0, 1:]
        if not 0 < len(result) <= LIMIT:
            raise ValueError("output over budget")
        return ResearchModelReply(tok.decode(result, skip_special_tokens=True), ids.size(1), len(result))

    return count, predict


def observe(reply):
    return dict(raw=src.literal_digest(reply.text), calls=1,
                input=reply.input_tokens, output=reply.output_tokens)


async def dispatch(memory, question, refs, prompt, size, kind, count, predict):
    sent = []
    rendered = ExtractiveEvidenceReader.render(prompt)
    if not 0 < size == count(rendered) <= plan.BUDGET:
        raise ValueError("rendered prompt drift")

    async def transport(text, allowance):
        if (text != rendered or sent or allowance.input_tokens != plan.BUDGET
                or allowance.max_output_tokens != LIMIT):
            raise ValueError("model input drift")
        reply = await asyncio.to_thread(predict, text)
        sent.append(reply)
        return reply

    adapter = kind(transport, count_output=count)
    binding = plan.ModelBinding(task="reader", endpoint="local", adapter_id="flan",
                                adapter=adapter, context_tokens=plan.BUDGET + LIMIT,
                                max_output_tokens=LIMIT, count_mode="exact")
    route = plan.RouteRequest(task="reader", endpoint="local", authorized_ids={"flan"},
                              input_tokens=plan.BUDGET, output_tokens=LIMIT, min_count_mode="exact")

    async def grant(selected, request, args):
        return selected is binding and request == route and args[0] == prompt

    runtime = plan.ModelRuntime(plan.ModelRouter([binding]), authorize=grant,
                                count_input=lambda b, args: count(b.adapter.render(args[0])))
    start = perf_counter()
    answer = await memory.answer_from_evidence(question, ((refs,),), reader=runtime.bind(route))
    ms = round(1000 * (perf_counter() - start), 2)
    if answer.total_model_calls != len(sent) or len(runtime.receipts) != len(sent):
        raise ValueError("unaccounted call")
    if not sent:
        if (kind is not ExtractiveEvidenceReader or answer.status != "output_budget"
                or adapter.can_complete(prompt, LIMIT) or answer.answer):
            raise ValueError("unexpected blocked dispatch")
        return dict(status="output_budget", ms=ms, calls=0)
    if (sent[0].input_tokens != size or answer.counted_input != size or answer.input_tokens != size
            or answer.output_tokens != sent[0].output_tokens or answer.status not in
            {"proposed", "answered", "abstained", "incomplete_answer"}
            or answer.citations != (refs if answer.answer else ())
            or any(r not in refs for r in answer.reader_citations)
            or len(answer.reader_citations) != int(kind is LocatedSpan and bool(answer.answer))):
        raise ValueError("delivery mismatch")
    return dict(status=answer.status, ms=ms, **observe(sent[0]), final=src.literal_digest(answer.answer),
                host=int(answer.answer_source == "evidence"), declared=src.coordinates(answer.reader_citations))


async def replay(db, query, corpus, ranker, frozen, count, predict, null_read=None):
    question = query["question"]
    rows = src.ranked(question, corpus, role_aware=ranker == "role_aware")
    if (src.stable(question) != frozen["question_digest"]
            or [[r.source_id, len(r.text)] for r in rows] != frozen["ranking"]
            or {r.source_id: src.stable(r.text) for r in rows} != frozen["source_digests"]):
        raise ValueError("ranking or source drift")
    scope = src.MemoryScope("development", session_id=query["case_id"])
    pipe = plan.EnvelopePool(await src.seed(db, scope, question, rows))
    pipe.arm = "envelope"
    output = {}
    async with src.AgentMemory.local(db, scope=scope, recall_pipeline=pipe,
                                     limits=src.CANDIDATE_LIMITS) as memory:
        _, bundle, _ = await memory._evidence_candidates(question)
        plan.require_validated_delivery(bundle)
        pool = {m.id: m.text for m in bundle.relevant_memories}
        for arm in plan.ARMS:
            p = frozen["arms"][arm]
            if p["guarded"] != list(pool) or p["packed"] != pipe.last:
                raise ValueError("guard drift")
            if not p["spans"]:
                if p["tokens"]:
                    raise ValueError("empty packet with tokens")
                modes = ("qa",) if null_read else ("quote", "span")
                output[arm] = {k: dict(calls=0, status="no_plan") for k in modes}
                continue
            if arm == "joint_rescue" and frozen["arms"]["envelope"]["spans"] == p["spans"]:
                if frozen["arms"]["envelope"]["tokens"] != p["tokens"]:
                    raise ValueError("identical plan drift")
                output[arm] = output["envelope"]  # paired counterfactual, no repeat generation
                continue
            refs = tuple(SourceEvidence(k, sha256(pool[k].encode()).hexdigest(), len(pool[k]),
                                        SourceSpan(a, b)) for k, a, b in p["spans"])
            prompt = plan.minimum_evidence(plan.snapshot_delivery_bundle(bundle), question,
                ((refs,),), input_budget=plan.BUDGET, item_limit=src.DEPTH,
                count_input=lambda s: count(ExtractiveEvidenceReader.render(s)))
            if (prompt.status != "covered" or prompt.citations != refs
                    or prompt.input_tokens != p["tokens"] or p["status"] != "partial"):
                raise ValueError("packet reconstruction drift")
            if null_read:
                output[arm] = {"qa": await null_read(memory, question, refs, prompt.prompt)}
                continue
            pair = {}
            for name, kind in (("quote", ExtractiveEvidenceReader), ("span", LocatedSpan)):
                pair[name] = await dispatch(memory, question, refs, prompt.prompt,
                                            p["tokens"], kind, count, predict)
            if pair["quote"]["calls"] and pair["quote"]["raw"] != pair["span"]["raw"]:
                raise ValueError("unpaired generation")
            output[arm] = pair
    return output


async def freeze(root, digest, model):
    trace = root / "envelope-trace.json"
    blind = root / "blind.json"
    data = json.loads(trace.read_bytes())
    if (src.sha(trace) != digest or data["blind_sha256"] != src.sha(blind)
            or data["data_sha256"] != src.DATASET_SHA256 or data["schema"] != plan.SCHEMA
            or data["budget"] != plan.BUDGET or data["model_calls"] != 0
            or len(data["rows"]) != 50 or {x["case_id"] for x in data["rows"]} != plan.development_ids()):
        raise ValueError("blind input drift")
    null_read = None
    if model in READERS:
        from transformers import AutoTokenizer
        tokenizer = AutoTokenizer.from_pretrained(root / "tokenizer", local_files_only=True)
        _, _, count = plan.bind(tokenizer)
        null_read = runner(root, model)
        predict = None
    else:
        count, predict = load(root / model, MODELS[model])
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        for i, (raw, frozen) in enumerate(zip(json.loads(blind.read_bytes())["rows"], data["rows"], strict=True)):
            q, c = raw["query"], raw["corpus"]
            if set(q) != {"question", "case_id", "question_date"} or q["case_id"] != frozen["case_id"]:
                raise ValueError("bad query")
            c = plan.visible(q, c, {s["source_id"]: s["occurred_at"] for s in c["sessions"]})
            prompt = ExtractiveEvidenceReader.render(json.dumps(dict(question=q["question"], evidence=[])))
            result = {} if null_read else {"empty": observe(predict(prompt))}
            for ranker in plan.RANKERS:
                result[ranker] = await replay(Path(tmp) / f"{i}-{ranker}.db", q, c, ranker,
                                              frozen["rankers"][ranker], count, predict, null_read)
            results[q["case_id"]] = result
    src.dev.write_new(root / (model + ".json"), dict(trace=digest, model=MODELS[model], rows=results))


def metrics(rec, gold, ref, complete):
    called = rec["calls"]
    returned = int(bool(rec.get("final")))
    exact = int(bool(ref) and rec.get("final") == ref)
    cited = src.coverage(rec.get("declared", []), gold)
    return dict(calls=called, input=rec.get("input", 0), output=rec.get("output", 0),
                raw_exact=int(bool(ref) and rec.get("raw") == ref), exact=exact,
                complete=complete, read_complete=complete * called, exact_complete=exact * complete,
                returned=returned, false_return=returned * int(not gold), host=rec.get("host", 0),
                no_plan=int(rec["status"] == "no_plan"), output_block=int(rec["status"] == "output_budget"),
                no_return_answerable=int(bool(gold)) * (1 - returned),
                cited_overlap=int(bool(cited["any_turns"])), exact_overlap=exact * int(bool(cited["any_turns"])))


def score(root, model, digest, data):
    path = root / (model + ".json")
    trace = json.loads(path.read_bytes())
    source = json.loads((root / "envelope-score.json").read_bytes())
    expected = plan.development_ids()
    if (src.sha(path) != digest or trace["trace"] != source["trace_sha256"]
            or trace["model"] != MODELS[model] or src.sha(data) != src.DATASET_SHA256
            or set(trace["rows"]) != expected or len(source["cases"]) != 50):
        raise ValueError("score mismatch")
    control, totals, times, cases = [], {}, {}, []
    truth = {key: r for r in json.loads(data.read_bytes())
             if (key := "case-" + src.stable(r["question_id"])[:24]) in expected}
    for row in source["cases"]:
        key = row["case_id"]
        raw = truth.pop(key)
        result = trace["rows"][key]
        gold = {} if "_abs" in raw["question_id"] else src.labels(raw)
        ref = src.literal_digest(raw["answer"]) if gold else None
        summary = {}
        if model not in READERS:
            empty = result["empty"]
            summary["empty"] = dict(exact=int(bool(ref) and empty["raw"] == ref),
                                    input=empty["input"], output=empty["output"], calls=1)
        for ranker in plan.RANKERS:
            prior = row["rankers"][ranker]
            names = ("baseline_full", "baseline_complete", "baseline_tokens", "joint_full",
                     "joint_complete", "joint_tokens", "joint_trials")
            control.append(" ".join([key, ranker] + [str(prior[k]) for k in names]))
            for arm, prefix in zip(plan.ARMS, ("baseline", "joint"), strict=True):
                full = prior[prefix + "_complete"]
                for mode in (("qa",) if model in READERS else ("quote", "span")):
                    rec = result[ranker][arm][mode]
                    if mode != "qa" and rec["calls"] and rec["input"] != prior[prefix + "_tokens"]:
                        raise ValueError("score input drift")
                    name = ranker + "_" + prefix + "_" + mode
                    m = metrics(rec, gold, ref, full)
                    if mode == "qa":
                        keep = int(rec.get("keep", False))
                        m.update(overflow=int(rec["status"] == "retokenized_overflow"),
                                 null=int(rec["status"] == "explicit_abstain"),
                                 invalid=int(rec["status"] in ("invalid_answer", "rendered_count_over_budget")),
                                 filtered_exact=m["exact"] * keep, filtered_return=m["returned"] * keep,
                                 filtered_false=m["false_return"] * keep,
                                 full_cite=src.coverage(rec.get("declared", []), gold)["all_full"],
                                 extracted=rec.get("extracted", 0), multi=int(len(gold) > 1))
                        if m["no_plan"] + m["overflow"] + m["null"] + m["invalid"] + m["returned"] != 1:
                            raise ValueError("unaccounted answer decision")
                        del m["raw_exact"]
                    if prefix == "joint":
                        before = summary[ranker + "_baseline_" + mode]
                        m.update(gain=int(m["exact"] > before["exact"]), loss=int(m["exact"] < before["exact"]),
                                 extra_full_exact=prior["gained"] * m["exact"],
                                 extra_full_return=prior["gained"] * m["returned"])
                    summary[name] = m
                    if rec["calls"]:
                        times.setdefault(name, []).append(rec["ms"])
        for name, m in summary.items():
            totals.setdefault(name, Counter()).update(m)
        cases.append(dict(case_id=key, answerable=int(bool(gold)), comparable=int(bool(ref)), arms=summary))
    if (truth or sum(c["comparable"] for c in cases) != 39 or sum(c["answerable"] for c in cases) != 44
            or sha256("\n".join(sorted(control)).encode()).hexdigest() != CONTROL):
        raise ValueError("prior control drift")
    for name, t in times.items():
        totals[name]["dispatch_p95_ms"] = sorted(t)[ceil(0.95 * len(t)) - 1]
    print("HANDOFF", json.dumps(dict(model=model, trace_sha256=digest, qa_accuracy=None,
                                    token_cap=256, comparable=39, totals=totals), sort_keys=True))
    for c in cases:
        print("CASE", model, json.dumps(c, separators=(",", ":")))


if __name__ == "__main__":
    op, root, model, digest, *rest = sys.argv[1:]
    if op == "freeze":
        asyncio.run(freeze(Path(root), digest, model))
    elif op == "score":
        score(Path(root), model, digest, Path(rest[0]))
    else:
        raise ValueError("unexpected command")
