"""One-off paired MiniLM replay on #71. Freeze before development scoring."""
import asyncio
from collections import Counter
import json
from pathlib import Path
import sys
import tempfile
from time import perf_counter

from . import v8_reader_delivery as src
from .v8_adaptive_handoff import choose_plan
from .v8_mandatory_plan_audit import prepare

TRACE = "6efaa0b776a5b20cb072d4df5d220bb1fb0002170ac9bb71849c7b12100cb47e"


async def dispatch(memory, reader, sent, audit, question, packet, pool):
    sent.clear()
    audit.clear()
    start = perf_counter()
    answer = (await memory.answer_from_evidence(question, ((packet.citations,),), reader=reader)
              if packet.citations else src.EvidenceAnswer(packet.status))
    ev = [e for p in sent for e in p["evidence"]]
    spans = [[e["id"], e["start"], e["end"]] for e in ev]
    delivered = src.coordinates(answer.citations)
    declared = src.coordinates(answer.reader_citations)
    tokens = answer.input_tokens or 0
    if (len(sent) != len(audit) or len(sent) != answer.total_model_calls or len(sent) > 1
            or spans != src.coordinates(packet.citations)
            or any(pool[e["id"]][e["start"]:e["end"]] != e["text"] for e in ev)
            or tokens != (packet.input_tokens or 0) or (sent and answer.counted_input != tokens)
            or (answer.output_tokens or 0) != 0 or bool(delivered) != bool(answer.answer)
            or delivered != (spans if answer.answer else [])
            or len(declared) != int(bool(answer.answer)) or any(s not in delivered for s in declared)):
        raise ValueError("delivery drift")
    src.validate_generation_audit(audit[0] if audit else None, len(sent), 0, delivered)
    return dict(status=answer.status, calls=len(sent), input=tokens, sent=spans, delivered=delivered,
                declared=declared, literal=src.literal_digest(answer.answer),
                dispatch_ms=round((perf_counter() - start) * 1000, 3))


async def replay(db, query, record, role, reader, sent, audit):
    question = query["question"]
    rows = src.ranked(question, record, role_aware=role)
    scope = src.MemoryScope("development", session_id=query["case_id"])
    pipeline = await src.seed(db, scope, question, rows)
    async with src.AgentMemory.local(db, scope=scope, recall_pipeline=pipeline,
                                     limits=src.CANDIDATE_LIMITS) as memory:
        bundle = await memory.recall(question)
        pool = {m.id: m.text for m in bundle.relevant_memories}
        if list(pool.items()) != [(r.source_id, r.text) for r in rows
                                  if len(r.text) <= src.MAX_SOURCE_WINDOW_CHARS]:
            raise ValueError("candidate drift")
        plans, packets = {}, {}
        for limit in (256, 384, 512):
            counter = reader.evidence_counter(src.MemoryQuery(scope, question), limit)
            detail = {}
            start = perf_counter()
            packet = src.ranked_evidence(question, bundle, count_input=counter,
                                         input_budget=limit, item_limit=src.DEPTH, diagnostics=detail)
            cost = round((perf_counter() - start) * 1000, 3)
            if packet != await memory.prepare_evidence(question, reader=reader, input_budget=limit):
                raise ValueError("native plan drift")
            plans[str(limit)] = dict(status=packet.status, spans=src.coordinates(packet.citations),
                                     rendered_tokens=packet.input_tokens or 0, diagnostics=detail,
                                     plan_ms=cost)
            packets[str(limit)] = packet
        decisions = {}
        for limit in ("256", "384"):
            chosen, reason = choose_plan(plans[limit], lambda: plans["512"])
            decisions["adaptive" + limit] = dict(plan="512" if chosen is plans["512"] else limit,
                                                  reason=reason)
        results = {k: await dispatch(memory, reader, sent, audit, question, p, pool)
                   for k, p in packets.items()}
        return dict(ranking=[r.source_id for r in rows], pool=list(pool), plans=plans,
                    decisions=decisions, results=results)


async def freeze(root):
    sent, audit = [], []
    reader = src.offline_span_reader(root / "selector", sent, audit.append)
    blind = json.loads((root / "blind.json").read_bytes())
    if blind["dataset"] != src.DATASET_SHA256 or len(blind["rows"]) != 50:
        raise ValueError("invalid cohort")
    output = []
    with tempfile.TemporaryDirectory() as work:
        for i, row in enumerate(blind["rows"]):
            q = row["query"]
            arms = {name: await replay(Path(work) / f"{i}-{name}.db", q, row["corpus"],
                                       name == "role", reader, sent, audit)
                    for name in ("bm25", "role")}
            output.append(dict(case_id=q["case_id"], arms=arms))
    src.dev.write_new(root / "native-plans.json", dict(rows=output, model=src.SPANQA_REVISION,
                                                      blind_sha256=src.sha(root / "blind.json")))


def score(root, data, digest):
    trace = root / "native-plans.json"
    if src.sha(trace) != digest or src.sha(data) != src.DATASET_SHA256 or src.sha(root / "trace.json") != TRACE:
        raise ValueError("artifact or dataset drift")
    old = json.loads((root / "trace.json").read_bytes())["rows"]
    new = json.loads(trace.read_bytes())["rows"]
    ids = [r["case_id"] for r in old]
    if [r["case_id"] for r in new] != ids or len(set(ids)) != 50:
        raise ValueError("development cohort drift")
    truth = {key: row for row in json.loads(data.read_bytes())
             if (key := "case-" + src.stable(row["question_id"])[:24]) in ids}
    totals, cases = {}, []
    for row, prior in zip(new, old, strict=True):
        cid = row["case_id"]
        raw = truth[cid]
        abstain = "_abs" in raw["question_id"]
        gold = {} if abstain else src.labels(raw)
        reference = src.literal_digest(raw["answer"]) if gold else None
        scores = {}
        for method, arm in row["arms"].items():
            control = prior if method == "role" else prior["bm25_native256"]
            base = (control["paired"]["arms"]["native256"] if method == "role" else control["reader"])
            if (arm["ranking"] != control["ranking"] or arm["pool"] != control["pool"]
                    or any(arm["results"]["256"][k] != base[k] for k in
                           ("sent", "calls", "input", "delivered", "declared", "literal", "status"))):
                raise ValueError("256-token control mismatch")
            choices = {k: k for k in arm["results"]}
            choices.update({k: v["plan"] for k, v in arm["decisions"].items()})
            for name, plan in choices.items():
                key = method + "_" + name
                rec = arm["results"][plan]
                hit = int(bool(reference) and reference == rec["literal"])
                metrics = dict(calls=rec["calls"], input=rec["input"], exact=hit,
                               false_proposal=int(abstain and bool(rec["delivered"])),
                               over_budget=int(rec["status"] == "over_budget"))
                for stage in ("sent", "delivered", "declared"):
                    cov = src.coverage(rec[stage], gold)
                    metrics[stage] = cov["all_full"]
                    metrics[stage + "_turns"] = cov["full_turns"]
                metrics["exact_full"] = hit * metrics["declared"]
                scores[key] = metrics
                totals.setdefault(key, Counter()).update(metrics)
        cases.append(dict(case_id=cid, category=raw["question_type"], required=len(gold), arms=scores))
    src.dev.write_new(root / "native-score.json", dict(totals=totals, cases=cases, sha256=digest,
                                                       answer_accuracy=None, official_score_equivalent=False))
    print(json.dumps(totals, sort_keys=True))


if __name__ == "__main__":
    root = Path(sys.argv[2])
    if sys.argv[1] == "prepare":
        prepare(root / "prepared", root / "blind.json")
    elif sys.argv[1] == "freeze":
        asyncio.run(freeze(root))
    elif sys.argv[1] == "score":
        score(root, Path(sys.argv[3]), sys.argv[4])
    else:
        raise ValueError("invalid stage")
