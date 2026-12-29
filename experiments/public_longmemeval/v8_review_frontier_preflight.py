"""R12-R9e: actual R3 review frontier reachability, zero model generation.

The historical blind 512-token packet is restored exactly before evaluating
labelled coordinates. Static reachability is neither semantic support nor
review prompt feasibility. The wider window is diagnostic-only.
"""
import argparse
from pathlib import Path
import json

from . import v8_active_qa as qa
from . import v8_active_score as original
from . import v8_fixed_reader_preflight as fixed
from . import v8_protected_exchange as exchange
from . import v8_reader_oracle_preflight as oracle
from . import v8_reader_oracle_qa as private
from . import v8_shared_shard as shards
from . import v8_joint_packing_preflight as packing

CAPS = (8, 24, 64)
PINS = dict(schema="v8-review-frontier-preflight/1", receipt_sha256=fixed.RECEIPT_SHA256,
            dataset=qa.DATASET_SHA256, revision=qa.REVISION, weight_sha=qa.WEIGHTS,
            template_sha=qa.TEMPLATE, input_limit=fixed.LIMIT, caps=list(CAPS),
            generation_calls=0, formal_gate=False, delivery_authorized=False)


def freeze_case(query, record, count, expected):
    restored = fixed.restore_case(query, record, count, expected)
    pool = qa.projection(record, query["question_date"])
    ranked = tuple(qa.bm25(query["question"], [pool[k] for k in sorted(pool)], 64))
    baseline = tuple(r["source_id"] for r in restored["evidence"])
    return dict(case_id=query["case_id"], ranked=list(ranked), baseline=list(baseline),
                visible_count=len(pool), prompt_sha256=restored["original_prompt_sha256"],
                input=restored["original_input"], windows={
                    str(cap): list(exchange.review_window(pool, ranked, baseline, cap=cap))
                    for cap in CAPS})


def audit_case(row, query, record, required, count):
    pool = qa.projection(record, query["question_date"])
    ids = set(required or ())
    missing = ids - set(row["baseline"])
    fit = packing.required_fit(query, pool, row["ranked"], required, count)
    return dict(case_id=row["case_id"], refusal=required is None, required=len(ids),
                baseline_hits=len(ids)-len(missing), missing=len(missing),
                candidate_hits=len(ids & set(row["ranked"])), fit=fit["fit"],
                fit_status=fit["status"], windows={
                    str(cap): dict(sources=len(row["windows"][str(cap)]),
                                   missing_reachable=len(missing & set(row["windows"][str(cap)])),
                                   all_missing_reachable=bool(missing) and missing <= set(row["windows"][str(cap)]))
                    for cap in CAPS})


def summarize(rows):
    fixed.require(len(rows) == len({r["case_id"] for r in rows}) == 50
                  and sum(r["refusal"] for r in rows) == 6
                  and sum(r["required"] for r in rows) == 79)
    missing = [r for r in rows if not r["refusal"] and r["missing"]]
    feasible = [r for r in missing if 512 in r["fit"]]
    return dict(PINS, n=50, answerable=44, missing_cases=len(missing),
                feasible_missing_cases=len(feasible), qa_accuracy=None,
                windows={str(cap): dict(
                    all_missing_reachable=sum(r["windows"][str(cap)]["all_missing_reachable"] for r in missing),
                    feasible_missing_reachable=sum(r["windows"][str(cap)]["all_missing_reachable"] for r in feasible),
                    missing_turns_reachable=sum(r["windows"][str(cap)]["missing_reachable"] for r in missing))
                    for cap in CAPS})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    for mode in ("collect", "audit"):
        p = sub.add_parser(mode)
        for field in ("prepared", "weights", "selection"):
            p.add_argument(field, type=Path)
        if mode == "audit":
            p.add_argument("data", type=Path)
            p.add_argument("--digest", required=True)
    a = parser.parse_args()
    cohort = shards.official_cohort()
    expected = fixed.read_receipts(cohort)
    queries, corpus = qa.dev_inputs(a.prepared)
    fixed.require(set(queries) == set(corpus) == set(expected) == cohort)
    count, _, meter = qa.load_model(a.weights / qa.MODEL, max_calls=0)
    rows = [freeze_case(queries[k], corpus[k], count, expected[k]) for k in sorted(cohort)]
    fixed.require(not any(meter.values()))
    seal = dict(PINS, cohort_sha=shards.cohort_digest(cohort), rows=rows)
    if a.mode == "collect":
        print("FRONTIER_FROZEN", private.write_private(a.selection, seal), flush=True)
        return
    fixed.require(qa.sha(a.selection) == a.digest and json.loads(a.selection.read_bytes()) == seal)
    data = original._sealed(a.data, original.DATASET_SHA256)
    labels = oracle.coordinates(data, cohort)
    audited = [audit_case(r, queries[r["case_id"]], corpus[r["case_id"]],
                          labels[r["case_id"]], count) for r in rows]
    fixed.require(not any(meter.values()))
    for r in audited:
        print("FRONTIER_CASE", json.dumps(r, sort_keys=True, allow_nan=False), flush=True)
    print("FRONTIER_RESULT", json.dumps(summarize(audited), sort_keys=True, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
