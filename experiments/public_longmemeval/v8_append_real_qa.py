"""R10k: real QA on frozen R10i 2048-token packets, development only."""
import argparse
from collections import Counter
import json
from pathlib import Path
from time import perf_counter

from . import v8_active_qa as qa
from . import v8_active_score as original
from . import v8_append_control_preflight as preflight
from . import v8_fixed_reader_preflight as fixed
from . import v8_matched_qa as matched
from . import v8_reader_oracle_qa as private
from . import v8_shared_shard as shards
from . import v8_source_support_batch as batch
from . import v8_source_support_capture as capture
from . import v8_source_support_export as export
from . import v8_source_support_replay as replay

LIMIT = 2048
CALL_LIMIT = 2 * shards.SIZE
SELECTION_SHA = "6dfb80c17c4d3d61e8e30b62e6a5e1ae2232cc6129e7df5bf65ab21f64f7d8fd"
MAPPING = {"control": "direct", "guided": "append"}
PINS = dict(preflight.PINS, schema="v8-append-real-qa/1", input_limit=LIMIT,
            output_limit=qa.OUTPUT, seed=20261225, call_limit=CALL_LIMIT,
            selection_sha=SELECTION_SHA, arm_mapping=MAPPING,
            generation_calls=None, formal_gate=False, delivery_authorized=False)
need = matched.require


def selection(queries, corpus, count, cohort):
    need(set(queries) == set(corpus) == cohort)
    expected = fixed.read_receipts(cohort)
    need(set(expected) == cohort)
    rows = [preflight.freeze_case(queries[k], corpus[k], count, expected[k])
            for k in sorted(cohort)]
    value = dict(preflight.PINS, cohort_sha=shards.cohort_digest(cohort), rows=rows)
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    need(fixed.digest(raw) == SELECTION_SHA)
    return value


def orders(query, record, selected, count):
    need(query["case_id"] == record["case_id"] == selected["case_id"])
    pool = qa.projection(record, query["question_date"])
    ranked = selected["ranked"]
    need(len(ranked) <= 64 and len(set(ranked)) == len(ranked)
         and set(ranked) <= set(pool))
    arms, prompts = {}, {}
    for name, kind in MAPPING.items():
        p = selected[kind][str(LIMIT)]
        keys = p["keys"]
        need(len(keys) <= 24 and len(set(keys)) == len(keys)
             and set(keys) <= set(ranked) and all(len(pool[k].text) <= 4096 for k in keys))
        prompt = qa.prompt(qa.ANSWER, query, [pool[k] for k in keys])
        need(type(p["tokens"]) is int and 0 < p["tokens"] <= LIMIT
             and count(prompt) == p["tokens"] and fixed.digest(prompt) == p["sha256"])
        arms[name] = dict(ranked=list(ranked), packet=list(keys), prompt_tokens=p["tokens"])
        prompts[name] = prompt
    return arms, prompts


def capture_case(query, record, selected, count, predict, physical, *, reverse=False):
    before = capture.meter(physical)
    started = perf_counter()
    arms, prompts = orders(query, record, selected, count)
    packing_ms = 1000 * (perf_counter() - started)
    cache = {}
    for name in reversed(tuple(MAPPING)) if reverse else MAPPING:
        a, prompt = arms[name], prompts[name]
        a.update(sealed=None, seal_sha=None, receipt=None)
        if not a["packet"]:
            continue
        if prompt not in cache:
            need(physical.get("calls", 0) < CALL_LIMIT)
            old = capture.meter(physical)
            start = perf_counter()
            raw, inp, out = predict(prompt)
            elapsed = 1000 * (perf_counter() - start)
            need(type(raw) is str and type(inp) is int and inp == a["prompt_tokens"]
                 and type(out) is int and 0 <= out <= qa.OUTPUT
                 and capture.delta(capture.meter(physical), old)
                     == dict(calls=1, input=inp, output=out))
            sealed = replay.freeze(query, record, a["packet"], prompt, raw)
            cache[prompt] = dict(sealed=sealed, seal_sha=replay.fingerprint(sealed),
                                 receipt=dict(calls=1, input=inp, output=out, ms=elapsed))
        a.update(cache[prompt])
    row = dict(case_id=query["case_id"], arms=arms, packing_ms=packing_ms,
               planner=dict(status="not_used", calls=0, input=0, output=0, ms=0),
               physical=capture.delta(capture.meter(physical), before))
    return validate_case(query, record, selected, row, count)


def validate_case(query, record, selected, row, count):
    expected, prompts = orders(query, record, selected, count)
    need(row["case_id"] == query["case_id"] and set(row["arms"]) == set(MAPPING)
         and matched.number(row["packing_ms"])
         and row["planner"] == dict(status="not_used", calls=0, input=0, output=0, ms=0))
    total, cache = Counter(), {}
    for name in MAPPING:
        a, prompt = row["arms"][name], prompts[name]
        need(all(a[k] == v for k, v in expected[name].items()))
        s, u = a["sealed"], a["receipt"]
        if not a["packet"]:
            need(s is None and u is None and a["seal_sha"] is None)
            continue
        need(replay.fingerprint(s) == a["seal_sha"]
             and replay.freeze(query, record, a["packet"], prompt, s["raw"]) == s
             and type(u["calls"]) is int and u["calls"] == 1
             and type(u["input"]) is int and u["input"] == a["prompt_tokens"]
             and type(u["output"]) is int and 0 <= u["output"] <= qa.OUTPUT
             and matched.number(u["ms"]))
        value = (s, a["seal_sha"], u)
        if prompt in cache:
            need(cache[prompt] == value)
        else:
            cache[prompt] = value
            total.update(capture.meter(u))
    need(row["physical"] == capture.meter(total) and total["calls"] <= 2)
    return row


def collect(prepared, weights, output, shard):
    cohort = shards.official_cohort()
    keys = shards.partition(cohort, shard)
    queries, corpus = qa.dev_inputs(prepared)
    output = matched.reserve_output(output, pins=dict(PINS, shard=shard))
    count, predict, physical = qa.load_model(weights / qa.MODEL, max_calls=100, input_limit=LIMIT)
    plan = selection(queries, corpus, count, cohort)
    need(not any(physical.values()))
    plan_path = output.with_name(output.name + ".selection")
    need(private.write_private(plan_path, plan) == SELECTION_SHA)
    by = {v["case_id"]: v for v in plan["rows"]}
    rows = []
    for i, key in enumerate(keys):
        need(physical["calls"] + 2 <= CALL_LIMIT)
        rows.append(capture_case(queries[key], corpus[key], by[key], count, predict, physical,
                                 reverse=bool((i + shard) % 2)))
        print("APPEND_REAL_FROZEN_CASE", shard, i+1, capture.meter(physical), flush=True)
    total = Counter()
    for row in rows:
        total.update(row["physical"])
    need(capture.meter(total) == capture.meter(physical) and total["calls"] <= CALL_LIMIT)
    seal = dict(PINS, shard=shard, cohort_sha=shards.cohort_digest(cohort), rows=rows,
                usage=capture.meter(physical))
    print("APPEND_REAL_PREDICTIONS", shard, private.write_private(output, seal),
          seal["usage"], flush=True)


def verify(prepared, weights, output, digest, shard):
    cohort = shards.official_cohort()
    keys = shards.partition(cohort, shard)
    queries, corpus = qa.dev_inputs(prepared)
    need(qa.sha(output) == digest)
    seal = json.loads(output.read_bytes())
    need(all(seal.get(k) == v for k, v in PINS.items()) and seal["shard"] == shard
         and seal["cohort_sha"] == shards.cohort_digest(cohort)
         and [r["case_id"] for r in seal["rows"]] == list(keys))
    count, _, physical = qa.load_model(weights / qa.MODEL, max_calls=0, input_limit=LIMIT)
    plan = selection(queries, corpus, count, cohort)
    plan_path = output.with_name(output.name + ".selection")
    need(qa.sha(plan_path) == SELECTION_SHA and json.loads(plan_path.read_bytes()) == plan)
    by = {v["case_id"]: v for v in plan["rows"]}
    total = Counter()
    for row in seal["rows"]:
        key = row["case_id"]
        total.update(validate_case(queries[key], corpus[key], by[key], row, count)["physical"])
    need(not any(physical.values()) and capture.meter(total) == seal["usage"]
         and total["calls"] <= CALL_LIMIT)
    print("APPEND_REAL_REPLAY_VERIFIED", shard, digest, seal["usage"], flush=True)
    return seal, queries, corpus


def judge_batch(seal, queries, corpus, data, digest):
    out = export.build(seal, queries, corpus, data, digest)
    for diag, row in zip(out["rows"], seal["rows"], strict=True):
        diag.update(experiment="R12-R10k", arm_mapping=MAPPING,
                    packet_changed=row["arms"]["control"]["packet"] != row["arms"]["guided"]["packet"])
        for arm in diag["arms"].values():
            arm["logical_reader_usage"] = capture.meter(arm["reader_usage"] or {})
    batch.validate(out)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    for mode in ("collect", "export"):
        p = sub.add_parser(mode)
        for name in ("prepared", "weights", "prediction"):
            p.add_argument(name, type=Path)
        p.add_argument("--shard", type=int, required=True)
        if mode == "export":
            p.add_argument("data", type=Path)
            p.add_argument("output", type=Path)
            p.add_argument("--digest", required=True)
    a = parser.parse_args()
    if a.mode == "collect":
        collect(a.prepared, a.weights, a.prediction, a.shard)
    else:
        seal, q, c = verify(a.prepared, a.weights, a.prediction, a.digest, a.shard)
        data = original._sealed(a.data, original.DATASET_SHA256)
        value = judge_batch(seal, q, c, data, a.digest)
        print("APPEND_REAL_BATCH", a.shard, private.write_private(a.output, value),
              len(value["requests"]), flush=True)


if __name__ == "__main__":
    main()
