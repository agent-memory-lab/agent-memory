"""Same Reader, fresh conversation-cutoff dispatches. Strict 256 and budget controls."""
import asyncio
from collections import Counter
import json
from pathlib import Path
import sys
import tempfile

from . import v8_reader_delivery as src
from .v8_asof_probe import BASE, visible, stress
from .v8_native_handoff_probe import replay


async def run(root):
    path = root / "native-plans.json"
    control = json.loads(path.read_bytes())
    if src.sha(path) != BASE or src.sha(root / "blind.json") != control["blind_sha256"]:
        raise ValueError("control drift")
    rows = json.loads((root / "blind.json").read_bytes())["rows"]
    output, sent, audit = [], [], []
    reader = src.offline_span_reader(root / "selector", sent, audit.append)
    with tempfile.TemporaryDirectory() as work:
        for i, (row, old) in enumerate(zip(rows, control["rows"], strict=True)):
            q, raw = row["query"], row["corpus"]
            received = {r["source_id"]: r["occurred_at"] for r in raw["sessions"]}
            past = visible(q, raw, received)
            actual = visible(q, *stress(q, raw, received))
            if actual != past or q["case_id"] != old["case_id"]:
                raise ValueError("session cutoff contamination")
            eligible = set(src.turns(past))
            excluded = sorted(src.turns(raw).keys() - eligible)
            arms = {}
            for name in ("role", "bm25"):
                arm = await replay(Path(work) / f"{i}-{name}.db", q, actual, name == "role",
                                   reader, sent, audit)
                previous = old["arms"][name]
                if not set(arm["ranking"]) <= eligible:
                    raise ValueError("ineligible source reached retrieval")
                for limit, receipt in arm["results"].items():
                    if any(k not in eligible for k, _, _ in receipt["sent"]):
                        raise ValueError("ineligible source reached Reader")
                    if not excluded and any(receipt[k] != previous["results"][limit][k]
                                            for k in ("sent", "calls", "input", "declared", "literal")):
                        raise ValueError("stable history regressed")
                arms[name] = arm
            output.append(dict(case_id=q["case_id"], arms=arms, excluded=excluded))
    if len(output) != 50:
        raise ValueError("invalid cohort")
    src.dev.write_new(root / "past.json", dict(rows=output, model=src.SPANQA_REVISION, control=BASE))


def score(root, data, digest):
    trace = root / "past.json"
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
    src.dev.write_new(root / "past-score.json", dict(totals=totals, cases=cases, sha256=digest,
                                                       answer_accuracy=None, official_score_equivalent=False))
    print(json.dumps(totals, sort_keys=True))



if __name__ == "__main__":
    if sys.argv[1] == "freeze":
        asyncio.run(run(Path(sys.argv[2])))
    elif sys.argv[1] == "score":
        score(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
