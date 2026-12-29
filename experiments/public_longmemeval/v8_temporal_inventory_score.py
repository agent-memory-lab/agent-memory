"""R12-R6b evaluator-only lexical diagnosis of annotated development sources.

The R6a blind inventory is independently replayed and its frozen row digest
checked before opening any labels. No prediction, ranking change, raw text
output, model call, or formal question-answer metric is produced.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from . import v8_active_qa as qa
from . import v8_active_score as truth
from . import v8_shared_shard as shards
from . import v8_temporal_inventory as inv

FROZEN = "69997b12713fc5a7ab125cd1c6e2dfbe4cd5a3a5b19e98a3a748b1187b8988f0"


def audit_case(pool, ranked, required):
    if not required or not set(ranked) <= set(pool) or len(set(ranked)) != len(ranked):
        raise ValueError("invalid annotated source or candidate identity")
    visible = sorted(required.intersection(pool))
    top = sorted(required.intersection(ranked))
    return dict(required=len(required), visible=inv.summarize([pool[k] for k in visible]),
                top64=inv.summarize([pool[k] for k in top]))


def aggregate(rows):
    out = inv.aggregate(rows)
    out.update(cases=len(rows), required=sum(r["required"] for r in rows),
               visible_complete=sum(r["visible"]["records"] == r["required"] for r in rows),
               top64_complete=sum(r["top64"]["records"] == r["required"] for r in rows))
    return out


def prepare(prepared):
    cohort = shards.official_cohort()
    queries, corpus = qa.dev_inputs(prepared)
    rows = inv.collect(queries, corpus, cohort)
    payload = json.dumps(rows, sort_keys=True, separators=(",", ":"))
    if sha256(payload.encode()).hexdigest() != FROZEN:
        raise ValueError("R6a blind inventory replay mismatch")
    plans = {}
    for key in sorted(cohort):
        q = queries[key]
        pool = qa.projection(corpus[key], q["question_date"])
        rank = qa.bm25(q["question"], [pool[k] for k in sorted(pool)], 64)
        plans[key] = (q, pool, tuple(rank))
    return plans


def evaluate(plans, data):
    if len(plans) != 50:
        raise ValueError("fixed development cohort required")
    if qa.sha(data) != qa.DATASET_SHA256:
        raise ValueError("dataset digest mismatch")
    seen, groups = set(), {}
    abstained = 0
    for raw in json.loads(data.read_text(encoding="utf-8")):
        key = "case-" + truth.stable(raw["question_id"])[:24]
        if key not in plans:
            continue
        if key in seen:
            raise ValueError("duplicate development question")
        seen.add(key)
        q, pool, rank = plans[key]
        if q["question"] != raw["question"] or q["question_date"] != truth.timestamp(raw["question_date"]):
            raise ValueError("question identity drift")
        if "_abs" in raw["question_id"]:
            abstained += 1
            continue
        required, lost = truth.labelled_turn_ids(raw)
        if lost or not required:
            raise ValueError("unusable annotations")
        row = audit_case(pool, rank, required)
        groups.setdefault(raw["question_type"], []).append(row)
    if seen != set(plans) or abstained != 6:
        raise ValueError("incomplete development-only audit")
    rows = [r for group in groups.values() for r in group]
    if len(rows) != 44:
        raise ValueError("unexpected answerable count")
    return dict(schema="v8-temporal-inventory-labelled/1", frozen_rows_sha256=FROZEN,
                cohort_sha=shards.cohort_digest(plans), answerable=len(rows),
                excluded_abstain=abstained, all=aggregate(rows),
                by_category={k: aggregate(v) for k, v in sorted(groups.items())},
                generation_calls=0, formal_gate=False, qa_accuracy=None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prepared", type=Path)
    parser.add_argument("data", type=Path)
    args = parser.parse_args()
    # Do not open the evaluator projection or raw labels until blind replay
    # and all candidate lists have been constructed.
    plans = prepare(args.prepared)
    print("TEMPORAL_LABELLED_BLIND_REPLAY", FROZEN, len(plans), flush=True)
    print("TEMPORAL_LABELLED_RESULT", json.dumps(evaluate(plans, args.data), sort_keys=True))


if __name__ == "__main__":
    main()
