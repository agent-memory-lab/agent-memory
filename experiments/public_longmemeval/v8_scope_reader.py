"""Same Reader, fresh conversation-cutoff dispatches. Strict 256 and budget controls."""
import asyncio
from collections import Counter
import json
from pathlib import Path
import sys
import tempfile

from . import v8_reader_delivery as src
from .v8_asof_probe import BASE, visible, stress
from .v8_native_handoff_probe import dispatch
from .v8_speaker_policy import reserve
from agent_memory.retrieval.premise_discovery import _ranked_evidence, _update_interval
from time import perf_counter


CONTROL = "d660652702f24c3c738b3db307468f01c56a844d70564457285b2c9360dcd2b6"


async def replay(db, query, record, name, reader, sent, audit, old, index):
    question = query["question"]
    rows = src.ranked(question, record, role_aware=name == "role")
    roles = {f"{s['source_id']}.t{i:04d}": t["role"] for s in record["sessions"]
             for i, t in enumerate(s["turns"])}
    scope = src.MemoryScope("development", session_id=query["case_id"])
    pipeline = await src.seed(db, scope, question, rows)
    counter = reader.evidence_counter(src.MemoryQuery(scope, question), 256)
    async with src.AgentMemory.local(db, scope=scope, recall_pipeline=pipeline,
                                     limits=src.CANDIDATE_LIMITS) as memory:
        if [r.source_id for r in rows] != old["ranking"]:
            raise ValueError("ranking drift")
        observed = {}
        for mode in (("fixed", "speaker") if index % 2 else ("speaker", "fixed")):
            start = perf_counter()
            bundle = await memory.recall(question)
            pool = {m.id: m.text for m in bundle.relevant_memories}
            if list(pool) != old["pool"]:
                raise ValueError("guarded candidate drift")
            diag = {}
            demoted = []

            def update(item, terms):
                ref = _update_interval(item, terms)
                if ref and not reserve(question, roles[item.id], item.text):
                    demoted.append(item.id)
                    return None
                return ref

            packet = _ranked_evidence(question, bundle, count_input=counter, input_budget=256,
                                      item_limit=src.DEPTH, diagnostics=diag,
                                      amendment=update if mode == "speaker" else _update_interval)
            if packet.status not in {"partial", "over_budget"}:
                raise ValueError("unexpected planning status")
            r = await dispatch(memory, reader, sent, audit, question, packet, pool)
            if r["input"] > 256 or any(k not in roles for k, _, _ in r["sent"]):
                raise ValueError("time or budget error")
            if mode == "fixed" and any(r[k] != old["results"]["256"][k]
                    for k in ("sent", "calls", "input", "declared", "literal", "status")):
                raise ValueError("strict 256 control drift")
            observed[mode] = dict(**r, demoted=demoted,
                                  elapsed_ms=round(1000 * (perf_counter() - start), 3))
        return observed


async def run(root):
    path = root / "past.json"
    baseline = json.loads(path.read_bytes())
    if (src.sha(path) != CONTROL or baseline["control"] != BASE
            or src.sha(root / "blind.json") != "2b8e019ea6cfebf03a369bf649d8cd8fc28efc7eeb4475612128e5ec168ae572"):
        raise ValueError("control drift")
    rows = json.loads((root / "blind.json").read_bytes())["rows"]
    output, sent, audit = [], [], []
    reader = src.offline_span_reader(root / "selector", sent, audit.append)
    with tempfile.TemporaryDirectory() as work:
        for i, (row, old) in enumerate(zip(rows, baseline["rows"], strict=True)):
            q, raw = row["query"], row["corpus"]
            received = {r["source_id"]: r["occurred_at"] for r in raw["sessions"]}
            actual = visible(q, *stress(q, raw, received))
            if q["case_id"] != old["case_id"] or actual != visible(q, raw, received):
                raise ValueError("time gate drift")
            arms = {}
            for name in ("role", "bm25"):
                observed = await replay(Path(work) / f"{i}-{name}.db", q, actual, name,
                                        reader, sent, audit, old["arms"][name], i)
                arms[name] = dict(results=observed, decisions={})
            output.append(dict(case_id=q["case_id"], arms=arms, excluded=old["excluded"]))
    src.dev.write_new(root / "scope.json", dict(rows=output, model=src.SPANQA_REVISION, control=CONTROL))


def score(root, data, digest):
    trace = root / "scope.json"
    if src.sha(trace) != digest or src.sha(data) != src.DATASET_SHA256:
        raise ValueError("score identity drift")
    new = json.loads(trace.read_bytes())["rows"]
    ids = {r["case_id"] for r in new}
    if len(ids) != 50:
        raise ValueError("invalid cohort")
    truth = {key: row for row in json.loads(data.read_bytes())
             if (key := "case-" + src.stable(row["question_id"])[:24]) in ids}
    totals, cases = {}, []
    for row in new:
        cid = row["case_id"]
        raw = truth[cid]
        abstain = "_abs" in raw["question_id"]
        gold = {} if abstain else src.labels(raw)
        reference = src.literal_digest(raw["answer"]) if gold else None
        scores = {}
        for method, arm in row["arms"].items():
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
        cases.append(dict(case_id=cid, category=raw["question_type"], required=len(gold),
                          unavailable=len(set(gold).intersection(row["excluded"])), arms=scores))
    src.dev.write_new(root / "scope-score.json", dict(totals=totals, cases=cases, sha256=digest,
                                                       answer_accuracy=None, official_score_equivalent=False))
    print(json.dumps(totals, sort_keys=True))



if __name__ == "__main__":
    if sys.argv[1] == "freeze":
        asyncio.run(run(Path(sys.argv[2])))
    elif sys.argv[1] == "score":
        score(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
