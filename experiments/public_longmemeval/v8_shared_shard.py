"""Opt-in R12-E real matched comparison, two disjoint frozen development shards.

No private predictions leave the runner. Sharing one identical REVIEW per case
is a physical optimization only, not a change to the three logical policies.
The original full-cohort seals and evaluation entry points remain unchanged.
"""
import argparse
import asyncio
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from . import v8_active_qa as qa
from . import v8_matched_qa as matched
from . import v8_shared_qa as shared

SHARDS = 2
SIZE = 25
LIMIT = 4 * SIZE
JUDGE_LIMIT = len(matched.POLICIES) * SIZE
PINS = dict(shared.PINS, schema="v8-matched-qa/shared-shard/1",
            shard_count=SHARDS, call_limit=LIMIT, logical_call_limit=6 * SIZE)
# /1 and /2 remain historical; /3 additionally binds the adapter input digest.
RECEIPT_PINS = dict(PINS, schema="v8-matched-qa/shared-shard/2")
INPUT_RECEIPT_PINS = dict(PINS, schema="v8-matched-qa/shared-shard/3")


def partition(cohort, shard):
    matched.require(type(shard) is int and 0 <= shard < SHARDS
                    and len(cohort) == len(set(cohort)) == SIZE * SHARDS
                    and all(type(k) is str and re.fullmatch(r"case-[0-9a-f]{24}", k)
                            for k in cohort))
    return tuple(sorted(cohort)[shard::SHARDS])


def cohort_digest(cohort):
    return sha256(json.dumps(sorted(cohort), separators=(",", ":")).encode()).hexdigest()


def official_cohort():
    pins = qa.verify_protocol(qa.PROTOCOL_DIR)["artifacts"]
    name = "development.case-ids.json"
    raw = (qa.PROTOCOL_DIR / name).read_bytes()
    matched.require(sha256(raw).hexdigest() == pins[name])
    cohort = json.loads(raw)
    partition(cohort, 0)
    return set(cohort)


def validate_seal(seal, cohort, shard, visible=None):
    selected = partition(cohort, shard)
    independent_prompt = seal.get("schema") == INPUT_RECEIPT_PINS["schema"]
    observed = independent_prompt or seal.get("schema") == RECEIPT_PINS["schema"]
    pins = INPUT_RECEIPT_PINS if independent_prompt else RECEIPT_PINS if observed else PINS
    matched.require(all(seal.get(k) == v for k, v in pins.items())
                    and type(seal.get("shard")) is int and seal["shard"] == shard
                    and seal.get("cohort_sha") == cohort_digest(cohort))
    rows = seal["rows"]
    matched.require(type(rows) is list and tuple(r["case_id"] for r in rows) == selected)
    if visible is not None:
        matched.require(set(visible) == set(selected))
    logical, physical = Counter(), Counter()
    for row in rows:
        arms = row["arms"]
        matched.require(set(arms) == set(matched.POLICIES))
        for policy, arm in arms.items():
            matched.validate_arm(policy, arm, None if visible is None else visible[row["case_id"]])
            logical.update({k: arm[k] for k in matched.METERS})
        matched.require(all(a["initial"] == arms[matched.POLICIES[0]]["initial"]
                            for a in arms.values()))
        physical.update(shared.row_physical(row))
    shared.validate_receipt_rows(rows, observed=observed, independent_prompt=independent_prompt)
    matched.require(seal["usage"] == shared.usage(physical)
                    and seal["logical_usage"] == shared.usage(logical)
                    and shared.usage(seal["usage"]) == seal["usage"]
                    and shared.usage(seal["logical_usage"]) == seal["logical_usage"]
                    and 0 < physical["calls"] <= LIMIT
                    and 0 < logical["calls"] <= 6 * SIZE)
    return rows


def read_seal(path, digest, cohort, shard, visible=None):
    raw = path.read_bytes()
    matched.require(sha256(raw).hexdigest() == digest)
    seal = json.loads(raw)
    validate_seal(seal, cohort, shard, visible)
    return seal


async def collect(queries, corpus, count, predict, meter, shard, cohort, *, receipts=None,
                  independent_prompt=False):
    matched.require(set(queries) == set(corpus) == set(cohort)
                    and not any(shared.usage(meter).values()))
    selected = partition(cohort, shard)
    rows, visible, logical = [], {}, Counter()
    for index, key in enumerate(selected):
        query = queries[key]
        matched.require(query["case_id"] == key)
        pool = qa.projection(corpus[key], query["question_date"])
        visible[key] = set(pool)
        row = await shared.run_case(query, pool, count, predict, meter,
                                    order=(index * SHARDS + shard) % len(matched.POLICIES),
                                    receipts=receipts, independent_prompt=independent_prompt)
        rows.append(row)
        for arm in row["arms"].values():
            logical.update({k: arm[k] for k in matched.METERS})
        matched.require(meter["calls"] <= LIMIT)
        print("SHARD_FROZEN_CASE", shard, index + 1, shared.usage(meter), flush=True)
    pins = INPUT_RECEIPT_PINS if independent_prompt else RECEIPT_PINS if receipts is not None else PINS
    seal = dict(pins, shard=shard, cohort_sha=cohort_digest(cohort), rows=rows,
                usage=shared.usage(meter), logical_usage=shared.usage(logical))
    validate_seal(seal, cohort, shard, visible)
    return seal


async def collect_main(prepared, weights, output, shard):
    cohort = official_cohort()
    partition(cohort, shard)
    queries, corpus = qa.dev_inputs(prepared)
    matched.require(set(queries) == set(corpus) == cohort)
    output = matched.reserve_output(output, pins=dict(INPUT_RECEIPT_PINS, shard=shard,
                                    cohort_sha=cohort_digest(cohort)))
    receipts = []
    count, predict, meter = qa.load_model(weights / qa.MODEL, max_calls=LIMIT,
                                         receipt_observer=receipts.append)
    seal = await collect(queries, corpus, count, predict, meter, shard, cohort,
                         receipts=receipts, independent_prompt=True)
    raw = json.dumps(seal, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    with os.fdopen(os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        file.write(raw)
    digest = sha256(raw).hexdigest()
    read_seal(output, digest, cohort, shard)
    print("SHARD_PREDICTIONS", shard, digest, seal["usage"], seal["logical_usage"], flush=True)
    for row in seal["rows"]:
        print("SHARD_READER_RECEIPTS", shard,
              json.dumps(shared.receipt_diagnostic(row), allow_nan=False), flush=True)


def evaluate(seal, cohort, shard, data, classify=None):
    # Import the evaluator only after blind predictions are sealed.
    from . import v8_matched_score as scorer
    original = scorer.original
    validate_seal(seal, cohort, shard)
    truth = {}
    for gold in data:
        key = "case-" + original.stable(gold["question_id"])[:24]
        if key in cohort:
            matched.require(key not in truth)
            truth[key] = gold
    matched.require(set(truth) == set(cohort))
    required = {}
    for key, gold in truth.items():
        abstain = "_abs" in gold["question_id"]
        ids, lost = (set(), 0) if abstain else original.labelled_turn_ids(gold)
        matched.require(not lost and (abstain or bool(ids)))
        required[key] = ids
    matched.require(sum("_abs" in g["question_id"] for g in truth.values()) == 6
                    and sum(map(len, required.values())) == 79)
    selected = partition(cohort, shard)
    visible = {k: original._visible(truth[k]) for k in selected}
    rows = validate_seal(seal, cohort, shard, visible)
    return [scorer.diagnose_case(r, truth[r["case_id"]], required[r["case_id"]], classify)
            for r in rows]


def combine_diagnostics(parts, cohort):
    """Require both disjoint shards before a full-cohort report."""
    matched.require(set(parts) == set(range(SHARDS)))
    for shard, rows in parts.items():
        matched.require(tuple(r["case_id"] for r in rows) == partition(cohort, shard)
                        and all(set(r["arms"]) == set(matched.POLICIES) for r in rows))
    rows = sorted([r for part in parts.values() for r in part], key=lambda r: r["case_id"])
    matched.require(sum(r["abstain"] for r in rows) == 6 and
                    sum(r["required"] for r in rows) == 79)
    return rows


def score_main(prediction, digest, data, shard, *, upstream=None, judge_weights=None):
    from . import v8_matched_score as scorer
    matched.require((upstream is None) == (judge_weights is None))
    cohort = official_cohort()
    seal = read_seal(prediction, digest, cohort, shard)
    judge = (scorer.pinned_judge(upstream, judge_weights, limit=JUDGE_LIMIT)
             if upstream is not None else None)
    rows = evaluate(seal, cohort, shard,
                    scorer.original._sealed(data, qa.DATASET_SHA256), judge)
    for row in rows:
        print("SHARD_VERDICT" if judge else "SHARD_COVERAGE", json.dumps(row, allow_nan=False), flush=True)
    # A shard is not a full-cohort accuracy estimate.
    summary = dict(protocol=seal["schema"], shard=shard, shard_count=SHARDS,
                   n=len(rows), cohort_sha=seal["cohort_sha"], prediction_sha=digest,
                   reader_usage=seal["usage"], logical_reader_usage=seal["logical_usage"],
                   judge_usage=judge.ledger() if judge else None, dataset=qa.DATASET_SHA256,
                   formal_gate=False, qa_accuracy=None, actual_cost=None,
                   latency_scope="shared_execution_not_standalone")
    print("SHARD_RESULT" if judge else "SHARD_CONTROL", json.dumps(summary, allow_nan=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    a = sub.add_parser("collect")
    for key in ("prepared", "weights", "output"):
        a.add_argument(key, type=Path)
    a.add_argument("--shard", type=int, required=True)
    b = sub.add_parser("score")
    b.add_argument("prediction", type=Path)
    b.add_argument("digest")
    b.add_argument("data", type=Path)
    b.add_argument("--shard", type=int, required=True)
    b.add_argument("--upstream", type=Path)
    b.add_argument("--judge-weights", type=Path)
    args = vars(parser.parse_args())
    if args.pop("action") == "collect":
        asyncio.run(collect_main(**args))
    else:
        score_main(**args)


if __name__ == "__main__":
    main()
