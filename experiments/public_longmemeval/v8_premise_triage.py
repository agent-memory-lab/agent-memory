"""Read the two frozen N3c diagnostic job logs without invoking models or labels.

python -m experiments.public_longmemeval.v8_premise_triage shard0.log shard1.log
Requires both independently completed shards. The result is not formal QA.
"""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import random
import re

from . import v8_shared_shard as shards

ARMS = ("control", "guided")
METERS = ("calls", "input", "output")
LINE = re.compile(r"^(?:[^\t]+\t[^\t]+\t)?(?:\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d)\s+)?"
                  r"PREMISE_QA_(COVERAGE|VERDICT|CONTROL|RESULT) (\{.*\})\s*$")


def check(ok):
    if not ok:
        raise ValueError("invalid or incomplete premise QA diagnostic")


def meters(value, limit):
    check(all(type(value[k]) is int and value[k] >= 0 for k in METERS))
    check(value["calls"] <= limit and value["calls"] <= value["input"] <= 1024*value["calls"]
          and value["output"] <= 64*value["calls"])
    return Counter({k: value[k] for k in METERS})


def strip_verdict(row):
    return dict(row, arms={name: {k: v for k, v in a.items() if k not in ("verdict", "strict")}
                           for name, a in row["arms"].items()})


def validate_row(row):
    n = row["required"]
    check(type(n) is int and n >= 0 and row["abstain"] is (n == 0)
          and type(row["shared_reader"]) is bool and set(row["arms"]) == set(ARMS))
    check(row["planner_status"] in ("valid", "invalid", "over_budget"))
    raw, plan = {}, {}
    for name in ARMS:
        a = row["arms"][name]
        raw[name] = meters(a, 1)
        logical = meters(a["logical"], 2)
        plan[name] = {k: logical[k] - raw[name][k] for k in METERS}
        meters(plan[name], 1)
        check(plan[name]["calls"] == int(row["planner_status"] != "over_budget"))
        for key in ("initial", "sent", "cited"):
            hits = a[key+"_hits"]
            check(type(hits) is int and 0 <= hits <= n
                  and a[key+"_complete"] == int(n > 0 and hits == n))
        check(a["cited_hits"] <= a["sent_hits"] and a["probes"] == 0)
        check(a["status"] in ("hypothesis", "abstain", "invalid", "partial"))
        check(a["verdict"] in ("yes", "no", "unresolved", "no_delivery"))
        check((a["verdict"] != "no_delivery") == (a["status"] in ("hypothesis", "abstain")))
        expected = "abstain" if row["abstain"] else "hypothesis"
        check(type(a["strict"]) is int and a["strict"] == int(a["verdict"] == "yes" and a["status"] == expected))
        check(all(type(a[k]) in (int, float) and math.isfinite(a[k]) and a[k] >= 0
                  for k in ("ms", "retrieval_ms")) and a["retrieval_ms"] <= a["ms"])
    check(plan["control"] == plan["guided"])
    total = Counter(plan["control"]) + raw["control"]
    if row["shared_reader"]:
        check(raw["control"] == raw["guided"])
    else:
        total += raw["guided"]
    return total


def read_shard(lines, cohort):
    tables = {"COVERAGE": {}, "VERDICT": {}}
    seals = {}
    for line in lines:
        match = LINE.match(line.lstrip("\ufeff \t"))
        if not match:
            continue
        kind, payload = match.groups()
        row = json.loads(payload)
        if kind in tables:
            key = row["case_id"]
            check(key not in tables[kind])
            tables[kind][key] = row
        else:
            check(kind not in seals)
            seals[kind] = row
    check(set(seals) == {"CONTROL", "RESULT"})
    control, result = seals["CONTROL"], seals["RESULT"]
    for key in ("protocol", "shard", "n", "cohort_sha", "prediction_sha", "reader_usage"):
        check(control[key] == result[key])
    check(control["judge_usage"] is None
          and result["protocol"] == "v8-premise-qa/shard/1" and result["n"] == shards.SIZE
          and result["cohort_sha"] == shards.cohort_digest(cohort)
          and re.fullmatch(r"[0-9a-f]{64}", result["prediction_sha"]) is not None
          and all(s["formal_gate"] is False and s["qa_accuracy"] is None and s["actual_cost"] is None
                  and s["latency_scope"] == "shared_execution_not_standalone" for s in seals.values()))
    selected = set(shards.partition(cohort, result["shard"]))
    check(all(set(t) == selected for t in tables.values()))
    physical = Counter()
    for key in sorted(selected):
        row = tables["VERDICT"][key]
        check(tables["COVERAGE"][key] == strip_verdict(row))
        physical.update(validate_row(row))
    check(physical == meters(result["reader_usage"], 3*shards.SIZE))
    judge = result["judge_usage"]
    check(all(type(judge[k]) is int and judge[k] >= 0 for k in ("requested", *METERS))
          and judge["calls"] <= judge["requested"] <= 2*shards.SIZE)
    return result, tables["VERDICT"]


def summarize(parts, cohort):
    check(len(parts) == shards.SHARDS and {p[0]["shard"] for p in parts} == set(range(shards.SHARDS)))
    rows = {k: v for _, table in parts for k, v in table.items()}
    check(sum(len(t) for _, t in parts) == len(rows) and set(rows) == set(cohort))
    rows = [rows[k] for k in sorted(rows)]
    check(sum(r["abstain"] for r in rows) == 6 and sum(r["required"] for r in rows) == 79)
    stats = {}
    for name in ARMS:
        a = [r["arms"][name] for r in rows]
        q = [r["arms"][name] for r in rows if not r["abstain"]]
        stats[name] = dict(strict=sum(x["strict"] for x in a), correct_answer=sum(x["strict"] for x in q),
                           correct_refusal=sum(r["arms"][name]["strict"] for r in rows if r["abstain"]),
                           false_refusal=sum(x["status"] == "abstain" for x in q),
                           answer_on_refusal=sum(r["arms"][name]["status"] == "hypothesis" for r in rows if r["abstain"]),
                           invalid=sum(x["status"] == "invalid" for x in a),
                           unresolved=sum(x["verdict"] == "unresolved" for x in a),
                           capped_output=sum(x["output"] == 64 for x in a),
                           sent_hits=sum(x["sent_hits"] for x in q), sent_complete=sum(x["sent_complete"] for x in q),
                           cited_complete=sum(x["cited_complete"] for x in q),
                           raw={k: sum(x[k] for x in a) for k in METERS},
                           logical={k: sum(x["logical"][k] for x in a) for k in METERS},
                           shared_scope_latency_ms={str(p): sorted(x["ms"] for x in a)[math.ceil(p*len(a))-1]
                                                    for p in (.5, .95)})
    delta = [r["arms"]["guided"]["strict"] - r["arms"]["control"]["strict"] for r in rows]
    rng = random.Random(20261228)
    bootstrap = sorted(sum(rng.choices(delta, k=len(delta)))/len(delta) for _ in range(20000))
    categories = defaultdict(Counter)
    for r, d in zip(rows, delta, strict=True):
        c = categories[r["category"]]
        c.update(n=1, control=r["arms"]["control"]["strict"], guided=r["arms"]["guided"]["strict"],
                 fix=int(d > 0), regress=int(d < 0))
    def unknown(r, arm):
        a = r["arms"][arm]
        return int(a["verdict"] == "unresolved" and a["status"] == ("abstain" if r["abstain"] else "hypothesis"))
    return dict(n=len(rows), planner=dict(Counter(r["planner_status"] for r in rows)),
                shared=sum(r["shared_reader"] for r in rows), arms=stats,
                fix=delta.count(1), regress=delta.count(-1), delta=sum(delta)/len(delta),
                exploratory_case_bootstrap_95=[bootstrap[499], bootstrap[19499]],
                unresolved_delta_bounds=[(sum(delta)-sum(unknown(r,"control") for r in rows))/len(delta),
                                         (sum(delta)+sum(unknown(r,"guided") for r in rows))/len(delta)],
                by_category=dict(categories),
                usage={kind: {k: sum(p[0][kind][k] for p in parts) for k in METERS}
                       for kind in ("reader_usage", "judge_usage")},
                formal_gate=False, qa_accuracy=None, actual_cost=None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs=2, type=Path)
    args = parser.parse_args()
    cohort = shards.official_cohort()
    parts = [read_shard(p.read_text(encoding="utf-8-sig").splitlines(), cohort) for p in args.logs]
    print(json.dumps(summarize(parts, cohort), indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
