"""R12-F blind paired proposal experiment; never a production delivery policy."""
import asyncio
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys

from . import v8_active_qa as qa
from . import v8_matched_qa as matched

ARMS = ("bm25", "answer_first")
LIMIT = 150
PINS = dict(matched.PINS, schema="v8-answer-first-qa/1", call_limit=LIMIT)


def digest(value):
    return sha256(value.encode("utf-8")).hexdigest()


def body_digest(prompt):
    # Compare exactly the user-visible question/date/evidence, not the
    # intentionally different system instructions of the two policies.
    _, sep, tail = prompt.partition("<|im_start|>user\n")
    body, end, _ = tail.partition("<|im_end|>")
    matched.require(bool(sep and end))
    return digest(body)


def validate_arm(name, arm, visible=None):
    need = matched.require
    calls, inp, out = (arm[k] for k in matched.METERS)
    first = name == "answer_first"
    need(name in ARMS and all(type(x) is int for x in
         (calls, inp, out, arm["probes"], arm["scanned"])))
    need(0 <= calls <= 1 + int(first) and calls <= inp <= qa.INPUT * calls
         and 0 <= out <= qa.OUTPUT * calls and 0 <= arm["probes"] <= int(first)
         and arm["scanned"] >= 0 and matched.number(arm["ms"])
         and matched.number(arm["retrieval_ms"]) and arm["retrieval_ms"] <= arm["ms"])
    steps = arm["dispatches"]
    need(type(steps) is list and len(steps) == calls
         and [s["stage"] for s in steps] == (["first", "answer"] if first else ["answer"])[:calls])
    for s in steps:
        need(type(s["input"]) is int and 1 <= s["input"] <= qa.INPUT
             and type(s["output"]) is int and 0 <= s["output"] <= qa.OUTPUT
             and matched.number(s["ms"]) and s["ms"] <= arm["ms"]
             and all(type(s.get(k)) is str and re.fullmatch(r"[a-f0-9]{64}", s[k])
                     for k in ("prompt_sha256", "body_sha256")))
    need(sum(s["input"] for s in steps) == inp and sum(s["output"] for s in steps) == out)
    initial = matched.source_ids(arm["initial"], visible)
    sent = matched.source_ids(arm["sent"], visible)
    anchors = matched.source_ids(arm["anchors"], initial)
    state = arm["state"]
    need(state in (("unknown", "missing", "conflict") if first else ("baseline",)))
    need(not anchors if state in ("unknown", "baseline") else
         len(anchors) >= 2 if state == "conflict" else True)
    need(bool(sent) == bool(calls) and (not sent or arm["sent"][:len(arm["initial"])] == arm["initial"]))
    need(not arm["probes"] or state in ("missing", "conflict"))
    need(calls != 2 or (arm["probes"] == 1 and sent > initial))
    need(calls != 1 or sent == initial)
    status = matched.answer_fields(arm, sent)
    if first:
        # Even a correct, cited proposal is not evidence of semantic support.
        need(arm["policy"] == name and status == "partial")
        proposal = arm["proposal"]
        if proposal is not None:
            need(calls > 0 and matched.answer_fields(proposal, sent, proposal=True)
                 in ("hypothesis", "abstain"))
            need(arm["stop"] in ("proposal_only", "proposal_abstain", "unverified_conflict", "unsupported"))
            need(calls == 2 or state == "unknown")
    else:
        need("proposal" not in arm and "policy" not in arm)
        need(status not in ("hypothesis", "abstain") or calls == 1)


def validate_seal(seal, cohort, visible_by_case=None):
    need = matched.require
    need(all(seal.get(k) == v for k, v in PINS.items()))
    rows = seal["rows"]
    need(len(rows) == len(cohort) == 50 and {r["case_id"] for r in rows} == set(cohort))
    need(visible_by_case is None or set(visible_by_case) == set(cohort))
    total = Counter()
    for row in rows:
        arms = row["arms"]
        need(set(arms) == set(ARMS))
        visible = None if visible_by_case is None else visible_by_case[row["case_id"]]
        for name in ARMS:
            validate_arm(name, arms[name], visible)
            total.update({k: arms[name][k] for k in matched.METERS})
        a, b = (arms[k] for k in ARMS)
        need(a["initial"] == b["initial"])
        if a["calls"] and b["calls"]:
            need(a["dispatches"][0]["body_sha256"] == b["dispatches"][0]["body_sha256"])
    need(set(seal["usage"]) == set(matched.METERS) and
         all(type(seal["usage"][k]) is int and total[k] == seal["usage"][k] for k in matched.METERS)
         and 0 < total["calls"] <= LIMIT)
    return rows


def read_seal(path, expected, cohort, visible_by_case=None):
    raw = path.read_bytes()
    matched.require(sha256(raw).hexdigest() == expected)
    seal = json.loads(raw)
    validate_seal(seal, cohort, visible_by_case)
    return seal


async def collect(queries, corpus, count, predict, physical):
    matched.require(len(queries) == 50 and set(queries) == set(corpus)
                    and not any(physical.get(k, 0) for k in matched.METERS))
    rows, visible = [], {}
    for index, key in enumerate(sorted(queries)):
        q = queries[key]
        matched.require(q["case_id"] == key)
        pool = qa.projection(corpus[key], q["question_date"])
        visible[key] = set(pool)
        arms = {}
        order = ARMS if index % 2 == 0 else ARMS[::-1]
        for name in order:
            receipts = []
            def record(prompt):
                matched.require(physical["calls"] < LIMIT)
                before = {k: physical.get(k, 0) for k in matched.METERS}
                raw, inp, out = predict(prompt)
                matched.require({k: physical.get(k, 0) - before[k] for k in matched.METERS}
                                == dict(calls=1, input=inp, output=out))
                receipts.append(dict(prompt_sha256=digest(prompt), body_sha256=body_digest(prompt)))
                return raw, inp, out
            item = await (qa.run_arm("bm25", q, pool, count, record) if name == "bm25" else
                          qa.run_answer_first(q, pool, count, record))
            for step, receipt in zip(item["dispatches"], receipts, strict=True):
                matched.require(step.get("prompt_sha256", receipt["prompt_sha256"]) == receipt["prompt_sha256"])
                step.update(receipt)
            validate_arm(name, item, visible[key])
            arms[name] = item
        a, b = (arms[k] for k in ARMS)
        matched.require(a["initial"] == b["initial"])
        if a["calls"] and b["calls"]:
            matched.require(a["dispatches"][0]["body_sha256"] == b["dispatches"][0]["body_sha256"])
        rows.append(dict(case_id=key, arms=arms))
        print("ANSWER_FIRST_FROZEN_CASE", index + 1,
              {k: physical[k] for k in matched.METERS}, flush=True)
    seal = dict(PINS, rows=rows, usage={k: physical[k] for k in matched.METERS})
    validate_seal(seal, set(queries), visible)
    return seal, visible


async def main(prepared, weights, output):
    queries, corpus = qa.dev_inputs(prepared)
    output = matched.reserve_output(output, pins=PINS)
    # Enforce the experiment limit in both the collector and physical backend.
    count, predict, physical = qa.load_model(weights / qa.MODEL, max_calls=LIMIT)
    seal, visible = await collect(queries, corpus, count, predict, physical)
    raw = json.dumps(seal, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")
    with os.fdopen(os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        file.write(raw)
    checksum = sha256(raw).hexdigest()
    read_seal(output, checksum, set(queries), visible)
    print("ANSWER_FIRST_PREDICTIONS", checksum, seal["usage"], flush=True)


if __name__ == "__main__":
    asyncio.run(main(*map(Path, sys.argv[1:])))
