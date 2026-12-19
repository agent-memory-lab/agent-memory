"""Offline cross-reader control on the exact native role-adaptive384 packets.

Bind each occurrence via the public source revision. Freeze evidence and
accepted Reader proposals before accessing labels. Never emit raw prose.
"""
import asyncio
from collections import Counter
import json
from pathlib import Path
import sys
import tempfile
from time import perf_counter

from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from agent_memory.retrieval.evidence import SourceSpan
from agent_memory.retrieval.evidence_research_reader import (
    CompactGenerativeEvidenceReader, ResearchModelReply,
)
from . import v8_reader_delivery as src
from .v8_semantic_local import load_local_judge
from .v8_handoff_timing import BASE

INPUT, OUTPUT = 1024, 48


def bind(root, sent, audit):
    from transformers import AutoTokenizer

    model = root / "qwen"
    pins = json.loads((root / "pins.json").read_bytes())["files"]
    if {p.name for p in model.iterdir()} != set(pins) or any(
            src.sha(model / k) != v for k, v in pins.items()):
        raise ValueError("model drift")
    generate, count, runtime = load_local_judge(model)
    tokenizer = AutoTokenizer.from_pretrained(model, local_files_only=True, trust_remote_code=False)

    async def transport(prompt, allowance):
        if count(prompt) > allowance.input_tokens:
            raise ValueError("unsafe input count")
        sent.append(prompt)
        reply, n, length = await asyncio.to_thread(generate, prompt, allowance.max_output_tokens)
        return ResearchModelReply(reply, n, length)

    adapter = CompactGenerativeEvidenceReader(transport, count_output=lambda s: len(
        tokenizer(s, add_special_tokens=False).input_ids), audit=audit.append)
    binding = ModelBinding(adapter_id="qwen-citations", task="reader", endpoint="local",
                           adapter=adapter, count_mode="exact", context_tokens=INPUT+OUTPUT,
                           max_output_tokens=OUTPUT)
    route = RouteRequest(task="reader", endpoint="local", authorized_ids={"qwen-citations"},
                         input_tokens=INPUT, output_tokens=OUTPUT, min_count_mode="exact")

    async def grant(selected, request, args):
        return selected is binding and request == route

    engine = ModelRuntime(ModelRouter([binding]), authorize=grant,
                          count_input=lambda b, args: count(adapter.render(args[0])))
    return engine.bind(route), runtime


async def replay(db, row, ref, reader, sent, audit):
    query = row["query"]
    key, q = query["case_id"], query["question"]
    control = ref["arms"]["role"]
    plan = control["decisions"]["adaptive384"]["plan"]
    spans = control["plans"][plan]["spans"]
    if spans != control["results"][plan]["sent"] or ref["case_id"] != key:
        raise ValueError("frozen plan mismatch")
    ranked = src.ranked(q, row["corpus"])
    scope = src.MemoryScope("development", session_id=key)
    pipeline = await src.seed(db, scope, q, ranked)
    async with src.AgentMemory.local(db, scope=scope, recall_pipeline=pipeline,
                                     limits=src.CANDIDATE_LIMITS) as memory:
        bundle = await memory.recall(q)
        pool = {m.id: m.text for m in bundle.relevant_memories}
        if list(pool) != control["pool"] or [r.source_id for r in ranked] != control["ranking"]:
            raise ValueError("frozen candidate mismatch")
        if not spans:
            return dict(case_id=key, calls=0, input=0, output=0, status="no_plan",
                        sent=[], declared=[], literal=None, ms=0)
        refs = tuple(src.replace(src.SourceEvidence.from_quote(k, pool[k]), span=SourceSpan(a, b))
                     for k, a, b in spans)
        sent.clear()
        audit.clear()
        start = perf_counter()
        expected = await memory.prepare_evidence(q, ((refs,),), reader=reader, input_budget=INPUT)
        answer = await memory.answer_from_evidence(q, ((refs,),), reader=reader)
        selected = src.coordinates(answer.reader_citations)
        delivered = src.coordinates(answer.citations)
        if (len(sent) != len(audit) or len(sent) != answer.total_model_calls or len(sent) > 1
                or (sent and (expected.input_tokens != answer.input_tokens
                              or src.coordinates(expected.citations) != spans
                              or sent[0] != CompactGenerativeEvidenceReader.render(expected.prompt)))
                or (not sent and answer.status != "over_budget")
                or delivered != (spans if answer.answer else [])
                or any(s not in delivered for s in selected)
                or bool(answer.answer) != bool(selected)):
            raise ValueError("citation or model receipt drift")
        return dict(case_id=key, calls=len(sent), input=answer.input_tokens or 0,
                    output=answer.output_tokens or 0, status=answer.status,
                    outcome=audit[0]["reason"] if audit else "over_budget",
                    sent=spans if sent else [], declared=selected,
                    literal=src.literal_digest(answer.answer),
                    ms=round(1000 * (perf_counter()-start), 2))


async def run(root):
    path = root / "native-plans.json"
    if src.sha(path) != BASE:
        raise ValueError("unapproved control")
    prior = json.loads(path.read_bytes())
    if src.sha(root / "blind.json") != prior["blind_sha256"]:
        raise ValueError("blind input drift")
    data = json.loads((root / "blind.json").read_bytes())
    sent, audit = [], []
    reader, runtime = bind(root, sent, audit)
    results = []
    with tempfile.TemporaryDirectory() as work:
        for i, (row, ref) in enumerate(zip(data["rows"], prior["rows"], strict=True)):
            results.append(await replay(Path(work) / f"{i}.db", row, ref, reader, sent, audit))
            if len(results) % 10 == 0:
                print("completed", len(results), flush=True)
    src.dev.write_new(root / "cited.json", dict(rows=results, runtime=runtime, base=BASE))


def score(root, data, digest):
    trace = root / "cited.json"
    if src.sha(trace) != digest or src.sha(data) != src.DATASET_SHA256:
        raise ValueError("score identity drift")
    rows = json.loads(trace.read_bytes())["rows"]
    ids = {x["case_id"] for x in rows}
    truth = {key: r for r in json.loads(data.read_bytes())
             if (key := "case-" + src.stable(r["question_id"])[:24]) in ids}
    if set(truth) != ids or len(ids) != 50 or len(rows) != 50:
        raise ValueError("cohort drift")
    totals, results = Counter(), []
    for r in rows:
        item = truth[r["case_id"]]
        abstain = "_abs" in item["question_id"]
        gold = {} if abstain else src.labels(item)
        reference = src.literal_digest(item["answer"]) if gold else None
        hit = int(bool(reference) and reference == r["literal"])
        declared = src.coverage(r["declared"], gold)
        metrics = dict(calls=r["calls"], input=r["input"], output=r["output"],
                       sent=src.coverage(r["sent"], gold)["all_full"], declared=declared["all_full"],
                       declared_turns=declared["full_turns"], comparable=int(bool(reference)),
                       exact=hit, exact_declared=hit * declared["all_full"],
                       proposals=int(bool(r["declared"])), multiple=int(len(r["declared"]) > 1),
                       false_proposal=int(abstain and bool(r["declared"])))
        totals.update(metrics)
        results.append(dict(case_id=r["case_id"], category=item["question_type"],
                            required=len(gold), metrics=metrics))
    src.dev.write_new(root / "cited-score.json", dict(cases=results, totals=totals, trace=digest,
                                                     answer_accuracy=None, citation_entailment=None))
    print(json.dumps(totals, sort_keys=True))


if __name__ == "__main__":
    if sys.argv[1] == "blind":
        asyncio.run(run(Path(sys.argv[2])))
    elif sys.argv[1] == "score":
        score(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
