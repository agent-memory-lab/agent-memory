"""Evaluator-only cross-run opportunity audit; never import into retrieval.

This compares diagnostic verdicts, not causal effects. Oracle packets contain
labelled turns and are not an online strategy or a semantic sufficiency proof.
No generation, dataset access, private predictions or raw source output.
"""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re

DATASET = "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442"


def require(condition):
    if not condition:
        raise ValueError("incompatible or incomplete diagnostic logs")


def records(log, marker):
    pattern = re.compile(r"(?:^|\s)" + re.escape(marker) + r" (\{.*\})\s*$")
    return [json.loads(m[1]) for line in log.splitlines() if (m := pattern.search(line))]


def indexed(rows, ids):
    result = {r["case_id"]: r for r in rows}
    require(len(rows) == len(result) and set(result) == ids)
    return result


def audit_rows(control_rows, pack_rows, oracle_rows, cohort):
    require(len(cohort) == 50 and all(re.fullmatch(r"case-[0-9a-f]{24}", k) for k in cohort))
    control = indexed(control_rows, cohort)
    pack = indexed(pack_rows, cohort)
    answerable = {k for k, r in control.items() if not r["abstain"]}
    require(len(answerable) == 44 and sum(r["required"] for r in control_rows) == 79)
    oracle = indexed(oracle_rows, answerable)
    groups, categories = defaultdict(Counter), defaultdict(Counter)
    opportunities = []
    for key in sorted(cohort):
        r, p = control[key], pack[key]
        a, b = r["arms"]["control"], p["budgets"]["512"]
        require(r["abstain"] == p["refusal"] and r["required"] == p["required"]
                and a["ranked_hits"] == p["candidate_hits"]
                and a["packed_hits"] == b["control_hits"]
                and a["reader_usage"]["input"] == b["control_tokens"])
        if r["abstain"]:
            require(p["status"] == "refusal")
            continue
        o = oracle[key]
        require(o["category"] == r["category"] and p["status"] in
                ("not_visible", "not_in_pool", "canonical_measured"))
        ready = o["packet_status"] == "ready"
        require(o["packet_status"] in ("ready", "not_visible")
                and ready == (p["status"] != "not_visible"))
        if p["status"] == "canonical_measured":
            # This cohort has equal measured lengths; equal lengths do not prove equal prompts.
            require(o["input"] == p["required_tokens"]
                    and p["fit"] == [n for n in (256, 512, 1024, 2048) if o["input"] <= n])
            group = ("canonical_over_512" if 512 not in p["fit"] else
                     "packed_complete" if a["packed_hits"] == r["required"] else "fits_missing")
        else:
            group = p["status"]
        x, y = a["strict"] == "yes", ready and o["verdict"] == "yes"
        extra = [r["planner_usage"], r["relation_usage"]]
        row = dict(n=1, oracle_ready=int(ready), oracle_yes=int(y), blind_yes=int(x),
                   supported=int(a["supported_correct"]), both_yes=int(x and y),
                   only_oracle_yes=int(y and not x), only_blind_yes=int(ready and x and not y),
                   ready_both_no=int(ready and not x and not y),
                   extra_calls=sum(v["calls"] for v in extra),
                   extra_tokens=sum(v["input"] + v["output"] for v in extra))
        groups[group].update(row)
        categories[r["category"]].update(row)
        if y and not x:
            opportunities.append(dict(case_id=key, category=r["category"], group=group,
                                      oracle_input=o["input"], review=r["relation_status"],
                                      extra_calls=row["extra_calls"], extra_tokens=row["extra_tokens"]))
    require(sum(v["n"] for v in groups.values()) == 44)
    return dict(schema="v8-oracle-opportunity/1", groups=dict(groups), categories=dict(categories),
                opportunities=opportunities, formal_gate=False, qa_accuracy=None, actual_cost=None)


def main():
    from . import v8_protected_triage as protected
    from . import v8_shared_shard as shards

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("r3_shard0", "r3_shard1", "packing", "oracle"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    raw = [getattr(args, name).read_bytes() for name in ("r3_shard0", "r3_shard1", "packing", "oracle")]
    a, b, p, o = [v.decode("utf-8-sig") for v in raw]
    cohort = shards.official_cohort()
    rows = protected.part(a, cohort, 0)[0] + protected.part(b, cohort, 1)[0]
    for log, marker in ((p, "JOINT_PACK_RESULT"), (o, "ORACLE_DIRECT_RESULT")):
        summary = records(log, marker)
        require(len(summary) == 1 and summary[0]["dataset"] == DATASET
                and summary[0]["formal_gate"] is False and summary[0]["qa_accuracy"] is None)
    result = audit_rows(rows, records(p, "JOINT_PACK_CASE"), records(o, "ORACLE_DIRECT_VERDICT"), cohort)
    result["log_sha256"] = [sha256(v).hexdigest() for v in raw]
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
