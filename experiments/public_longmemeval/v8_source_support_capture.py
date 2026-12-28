"""R12-P3b: new 512-token compact-plan/same-pool QA with private evidence replay.

Development only. The control and guided arm have the same BM25 Top-64 pool,
full native Reader template and output cap. A plan is a hypothesis, not proof.
No evaluator data is accessed by collect. No raw text is printed or uploaded.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
from time import perf_counter

from . import v8_active_qa as qa
from . import v8_matched_qa as matched
from . import v8_premise_selection as selection
from . import v8_premise_shadow as shadow
from . import v8_reader_diagnostic as reader
from . import v8_reader_oracle_qa as private
from . import v8_shared_shard as shards
from . import v8_source_support_replay as replay
from . import v8_source_support_probe as support

ARMS = ("control", "guided")
LIMIT = 512
CALL_LIMIT = 3 * shards.SIZE
PINS = dict(matched.PINS, schema="v8-source-support-capture/1",
            input_limit=LIMIT, planner="compact", call_limit=CALL_LIMIT,
            formal_gate=False, delivery_authorized=False)
need = matched.require


def meter(m):
    return {k: m.get(k, 0) for k in matched.METERS}


def delta(a, b):
    return {k: a[k] - b[k] for k in matched.METERS}


def orders(query, record, plan, count):
    need(query["case_id"] == record["case_id"])
    pool = qa.projection(record, query["question_date"])
    base = tuple(qa.bm25(query["question"], [pool[k] for k in sorted(pool)], 64))
    # Restrict every premise lane to the exact original pool. Append any
    # unranked baseline entries so the guided arm is a true permutation.
    restricted = {k: pool[k] for k in base}
    guided = (tuple(dict.fromkeys((*selection.premise_order(query, restricted, plan), *base)))
              if plan is not None else base)
    need(len(guided) == len(base) and set(guided) == set(base))
    result = {}
    for name, order in zip(ARMS, (base, guided), strict=True):
        keys = qa.pack(query, pool, order, count, LIMIT)
        prompt = qa.prompt(qa.ANSWER, query, [pool[k] for k in keys])
        inp = count(prompt)
        need(type(inp) is int and inp > 0 and (not keys or inp <= LIMIT))
        result[name] = dict(ranked=list(order), packet=list(keys), prompt_tokens=inp)
    return pool, result


def plan_case(query, count, predict):
    prompt = qa.prompt(selection.COMPACT_PLAN, query, ())
    n = count(prompt)
    need(type(n) is int and n > 0)
    if n > LIMIT:
        return None, dict(calls=0, input=0, output=0, status="over_budget", ms=0)
    return selection.question_plan(query, count, predict, planner_format="compact")


def capture_case(query, record, count, predict, physical, freeze_plan, *, reverse=False):
    before = meter(physical)
    plan, receipt = plan_case(query, count, predict)
    need(delta(meter(physical), before) == meter(receipt))
    freeze_plan(dict(case_id=query["case_id"], plan=plan, planner=receipt))
    started = perf_counter()
    pool, arms = orders(query, record, plan, count)
    packing_ms = 1000 * (perf_counter() - started)
    cache = {}
    for name in reversed(ARMS) if reverse else ARMS:
        a = arms[name]
        a.update(sealed=None, seal_sha=None, receipt=None)
        if not a["packet"]:
            continue
        prompt = qa.prompt(qa.ANSWER, query, [pool[k] for k in a["packet"]])
        if prompt not in cache:
            need(physical.get("calls", 0) < CALL_LIMIT)
            old = meter(physical)
            start = perf_counter()
            raw, inp, out = predict(prompt)
            elapsed = 1000 * (perf_counter() - start)
            need(type(raw) is str and type(inp) is int and inp == a["prompt_tokens"]
                 and type(out) is int and 0 <= out <= qa.OUTPUT
                 and delta(meter(physical), old) == dict(calls=1, input=inp, output=out))
            sealed = replay.freeze(query, record, a["packet"], prompt, raw)
            cache[prompt] = dict(sealed=sealed, seal_sha=replay.fingerprint(sealed),
                                receipt=dict(calls=1, input=inp, output=out, ms=elapsed))
        a.update(cache[prompt])
    row = dict(case_id=query["case_id"], plan=plan, planner=receipt, arms=arms,
               packing_ms=packing_ms, physical=delta(meter(physical), before))
    validate_case(query, record, row, count)
    return row


def validate_case(query, record, row, count):
    need(row["case_id"] == query["case_id"] == record["case_id"]
         and set(row["arms"]) == set(ARMS) and matched.number(row["packing_ms"]))
    rec, plan = row["planner"], row["plan"]
    prompt = qa.prompt(selection.COMPACT_PLAN, query, ())
    n = count(prompt)
    need(type(n) is int and n > 0 and matched.number(rec["ms"])
         and rec["status"] in ("valid", "invalid", "over_budget")
         and (rec["status"] == "valid") == (plan is not None))
    if n > LIMIT:
        need(rec["status"] == "over_budget" and meter(rec) == dict(calls=0,input=0,output=0))
    else:
        need(rec["status"] != "over_budget" and rec["calls"] == 1 and rec["input"] == n
             and type(rec["output"]) is int and 0 <= rec["output"] <= qa.OUTPUT
             and rec["prompt_sha256"] == reader.digest(prompt))
    if plan is not None:
        shadow.bound_plan(query["question"], query["question_date"], plan)
    pool, expected = orders(query, record, plan, count)
    total = Counter(meter(rec))
    cache = {}
    for name in ARMS:
        a = row["arms"][name]
        need(all(a[k] == v for k, v in expected[name].items()))
        if not a["packet"]:
            need(a["sealed"] is None and a["seal_sha"] is None and a["receipt"] is None)
            continue
        p = qa.prompt(qa.ANSWER, query, [pool[k] for k in a["packet"]])
        s, u = a["sealed"], a["receipt"]
        need(replay.fingerprint(s) == a["seal_sha"]
             and replay.freeze(query, record, a["packet"], p, s["raw"]) == s
             and u["calls"] == 1 and type(u["input"]) is int
             and u["input"] == a["prompt_tokens"] <= LIMIT
             and type(u["output"]) is int and 0 <= u["output"] <= qa.OUTPUT
             and matched.number(u["ms"]))
        value = (s, a["seal_sha"], u)
        if p in cache:
            need(cache[p] == value)
        else:
            cache[p] = value
            total.update(meter(u))
    need(row["physical"] == meter(total) and total["calls"] <= 3)
    return row


def collect(prepared, weights, output, shard):
    cohort = shards.official_cohort()
    keys = shards.partition(cohort, shard)
    queries, corpus = qa.dev_inputs(prepared)
    need(set(queries) == set(corpus) == cohort)
    output = matched.reserve_output(output, pins=dict(PINS, shard=shard))
    journal = output.with_name(output.name + ".plans")
    count, predict, physical = qa.load_model(weights / qa.MODEL, max_calls=100)
    rows, plans = [], []
    # Each plan is durably sealed before either answer dispatch.
    import os
    with os.fdopen(os.open(journal, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        def checkpoint(value):
            file.write(support.canonical(value).encode() + b"\n")
            file.flush()
            os.fsync(file.fileno())
            plans.append(value)
        for i, key in enumerate(keys):
            need(physical["calls"] + 3 <= CALL_LIMIT)
            rows.append(capture_case(queries[key], corpus[key], count, predict, physical,
                                     checkpoint, reverse=bool((i + shard) % 2)))
            print("SUPPORT_QA_FROZEN_CASE", shard, i+1, meter(physical), flush=True)
    total = Counter()
    for r in rows:
        total.update(r["physical"])
    need(meter(total) == meter(physical))
    seal = dict(PINS, shard=shard, cohort_sha=shards.cohort_digest(cohort), rows=rows,
                usage=meter(physical), journal_sha=qa.sha(journal))
    digest = private.write_private(output, seal)
    print("SUPPORT_QA_PREDICTIONS", shard, digest, seal["usage"], flush=True)


def verify(prepared, weights, output, digest, shard):
    cohort = shards.official_cohort()
    keys = shards.partition(cohort, shard)
    queries, corpus = qa.dev_inputs(prepared)
    need(set(queries) == set(corpus) == cohort and qa.sha(output) == digest)
    seal = json.loads(output.read_bytes())
    journal = output.with_name(output.name + ".plans")
    need(all(seal.get(k) == v for k,v in PINS.items()) and seal["shard"] == shard
         and seal["cohort_sha"] == shards.cohort_digest(cohort)
         and [r["case_id"] for r in seal["rows"]] == list(keys)
         and qa.sha(journal) == seal["journal_sha"])
    plans = [json.loads(line) for line in journal.read_bytes().splitlines()]
    need(plans == [{k:r[k] for k in ("case_id","plan","planner")} for r in seal["rows"]])
    count, predict, physical = qa.load_model(weights / qa.MODEL, max_calls=100)
    total = Counter()
    for r in seal["rows"]:
        key = r["case_id"]
        validate_case(queries[key], corpus[key], r, count)
        total.update(r["physical"])
    need(not any(meter(physical).values()) and meter(total) == seal["usage"]
         and total["calls"] <= CALL_LIMIT)
    return seal, queries, corpus


def review_case(query, record, row, classify):
    """Call only after independent tokenizer/packet replay; never grant authority."""
    results = {}
    for name in ARMS:
        a = row["arms"][name]
        if a["sealed"] is None:
            results[name] = dict(proposal_status="absent", full="not_applicable",
                                 cited="not_applicable", classifier_attempts=0)
        else:
            results[name] = replay.review(query, record, a["sealed"], a["seal_sha"], classify)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    for mode in ("collect", "verify"):
        p = sub.add_parser(mode)
        for name in ("prepared", "weights", "prediction"):
            p.add_argument(name, type=Path)
        p.add_argument("--shard", type=int, required=True)
        if mode == "verify":
            p.add_argument("--digest", required=True)
    a = parser.parse_args()
    if a.mode == "collect":
        collect(a.prepared, a.weights, a.prediction, a.shard)
    else:
        s, _, _ = verify(a.prepared, a.weights, a.prediction, a.digest, a.shard)
        print("SUPPORT_QA_REPLAY_VERIFIED", a.shard, a.digest, s["usage"], flush=True)


if __name__ == "__main__":
    main()
