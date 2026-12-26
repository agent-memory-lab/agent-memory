"""R12-G blind BM25 packet diagnostic. No label, oracle or judge input.

The paired prompts share ordered evidence and answer grammar. This is a private
development prediction seal, not a trusted delivery or formal QA result.
"""
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from time import perf_counter

from . import v8_active_qa as qa
from . import v8_matched_qa as matched
from . import v8_reader_diagnostic as probe

ARMS = ("direct", "guided")
# 50 pairs, one call per arm. The backend supports a 150-call configuration;
# the collector independently enforces the stricter 100-call bound.
LIMIT = 100
PINS = dict(matched.PINS, schema="v8-reader-blind/1", call_limit=LIMIT)
STATUSES = ("ready", "no_evidence", "over_budget")


def validate_seal(seal, cohort, visible=None):
    need = matched.require
    need(all(seal.get(k) == v for k, v in PINS.items()))
    rows = seal["rows"]
    need(len(rows) == len(cohort) == 50 and
         {r["case_id"] for r in rows} == set(cohort))
    need(visible is None or set(visible) == set(cohort))
    total = Counter()
    for row in rows:
        key = row["case_id"]
        need(row["status"] in STATUSES and row["delivery_status"] == "partial")
        sent = matched.source_ids(row["packet"], None if visible is None else visible[key])
        need(len(sent) <= 24 and matched.number(row["retrieval_ms"]))
        arms = row["arms"]
        if row["status"] != "ready":
            need(not arms and bool(sent) == (row["status"] == "over_budget"))
            continue
        need(bool(sent) and set(arms) == set(ARMS))
        for arm in arms.values():
            matched.answer_fields(arm, sent, proposal=True)
            calls, inp, out = (arm[k] for k in matched.METERS)
            need(all(type(v) is int for v in (calls, inp, out)) and calls == 1
                 and 0 < inp <= qa.INPUT and 0 <= out <= qa.OUTPUT
                 and matched.number(arm["ms"]))
            need(all(type(arm.get(k)) is str and
                     re.fullmatch(r"[a-f0-9]{64}", arm[k]) for k in
                     ("prompt_sha256", "response_sha256")))
            total.update({k: arm[k] for k in matched.METERS})
        need(arms["direct"]["prompt_sha256"] != arms["guided"]["prompt_sha256"])
    need(set(seal["usage"]) == set(matched.METERS) and
         all(type(seal["usage"][k]) is int and seal["usage"][k] == total[k]
             for k in matched.METERS) and total["calls"] <= LIMIT)
    return rows


def read_seal(path, checksum, cohort, visible=None):
    raw = path.read_bytes()
    matched.require(sha256(raw).hexdigest() == checksum)
    seal = json.loads(raw)
    validate_seal(seal, cohort, visible)
    return seal


def collect(queries, corpus, count, predict, physical):
    need = matched.require
    need(len(queries) == 50 and set(queries) == set(corpus)
         and all(physical.get(k, 0) == 0 for k in matched.METERS))
    rows, visible = [], {}
    for index, key in enumerate(sorted(queries)):
        q = queries[key]
        need(q["case_id"] == key and
             set(q) == {"case_id", "question", "question_date"})
        started = perf_counter()
        pool = qa.projection(corpus[key], q["question_date"])
        visible[key] = set(pool)
        keys = qa.pack(q, pool, qa.bm25(q["question"], list(pool.values()), 64),
                       count, qa.INITIAL)
        retrieval_ms = 1000 * (perf_counter() - started)
        reverse = bool(index % 2)
        order = ARMS[::-1] if reverse else ARMS
        elapsed = []
        def record(prompt):
            need(physical.get("calls", 0) < LIMIT)
            before = {k: physical.get(k, 0) for k in matched.METERS}
            t = perf_counter()
            raw, inp, out = predict(prompt)
            elapsed.append(1000 * (perf_counter() - t))
            need({k: physical.get(k, 0) - before[k] for k in matched.METERS}
                 == dict(calls=1, input=inp, output=out))
            return raw, inp, out
        if keys:
            result = probe.run_pair(q, pool, keys, count, record, reverse=reverse)
        else:
            result = dict(status="no_evidence", arms={}, delivery_status="partial")
        need(result["status"] in STATUSES)
        arms = result["arms"]
        if result["status"] == "ready":
            for name, ms in zip(order, elapsed, strict=True):
                arms[name]["ms"] = ms
        else:
            need(not elapsed and not arms)
        rows.append(dict(case_id=key, packet=list(keys), status=result["status"],
                         arms=arms, delivery_status="partial", retrieval_ms=retrieval_ms))
        print("READER_BLIND_CASE", index + 1,
              {k: physical.get(k, 0) for k in matched.METERS}, flush=True)
    seal = dict(PINS, rows=rows, usage={k: physical.get(k, 0) for k in matched.METERS})
    validate_seal(seal, set(queries), visible)
    return seal, visible


def main(prepared, weights, output):
    queries, corpus = qa.dev_inputs(prepared)
    output = matched.reserve_output(output, pins=PINS)
    count, predict, physical = qa.load_model(weights / qa.MODEL, max_calls=150)
    seal, visible = collect(queries, corpus, count, predict, physical)
    raw = json.dumps(seal, ensure_ascii=False, sort_keys=True,
                     allow_nan=False).encode("utf-8")
    with os.fdopen(os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        file.write(raw)
        file.flush()
        os.fsync(file.fileno())
    checksum = sha256(raw).hexdigest()
    read_seal(output, checksum, set(queries), visible)
    print("READER_BLIND_PREDICTIONS", checksum, seal["usage"], flush=True)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
