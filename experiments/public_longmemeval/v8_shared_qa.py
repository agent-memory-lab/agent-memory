"""R12-E shared-review causal control; distinct opt-in seal and physical ledger.

Reuse only the exact first rendered REVIEW within one question. Every arm
still reads and finalizes its own evidence through the original research
loop. Answers are never cached. No evaluator labels or model credentials.
"""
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

LIMIT = 200
PINS = dict(matched.PINS, schema="v8-matched-qa/shared-review/1",
            call_limit=LIMIT, logical_call_limit=matched.LIMIT)
REVIEW_PREFIX = f"<|im_start|>system\n{qa.REVIEW}<|im_end|>"
ANSWER_PREFIX = f"<|im_start|>system\n{qa.ANSWER}<|im_end|>"


def usage(meter):
    matched.require(set(meter) <= set(matched.METERS))
    result = {k: meter.get(k, 0) for k in matched.METERS}
    matched.require(all(type(v) is int and v >= 0 for v in result.values()))
    return result


def row_physical(row):
    """Derive physical calls from one review receipt and distinct answers."""
    arms, review = row["arms"], row["review"]
    logical = Counter()
    for arm in arms.values():
        logical.update({k: arm[k] for k in matched.METERS})
    first = [a["dispatches"][0] for a in arms.values() if a["dispatches"]]
    if not first:
        matched.require(review is None and
                        all(a["review_response_sha256"] is None for a in arms.values()))
        return usage(logical)
    matched.require(len(first) == len(matched.POLICIES) and type(review) is dict
                    and review["owner"] in arms)
    owner = arms[review["owner"]]["dispatches"][0]
    digest = review["response_sha256"]
    matched.require(type(digest) is str and re.fullmatch(r"[0-9a-f]{64}", digest) is not None
                    and review["dispatch"] == owner)
    for arm in arms.values():
        step = arm["dispatches"][0]
        matched.require(arm["review_response_sha256"] == digest
                        and all(step[k] == owner[k] for k in
                                ("stage", "input", "output", "prompt_sha256")))
    duplicates = len(first) - 1
    logical.subtract(calls=duplicates, input=duplicates * owner["input"],
                     output=duplicates * owner["output"])
    return usage(logical)


def validate_seal(seal, cohort, visible_by_case=None):
    matched.require(all(seal.get(k) == v for k, v in PINS.items()))
    rows = matched.validate_seal(dict(matched.PINS, rows=seal["rows"],
                                      usage=seal["logical_usage"]), cohort, visible_by_case)
    total = Counter()
    for row in rows:
        total.update(row_physical(row))
    matched.require(seal["usage"] == usage(total) == usage(seal["usage"])
                    and 0 < total["calls"] <= LIMIT)
    return rows


def read_seal(path, digest, cohort, visible_by_case=None):
    raw = path.read_bytes()
    matched.require(sha256(raw).hexdigest() == digest)
    seal = json.loads(raw)
    validate_seal(seal, cohort, visible_by_case)
    return seal


async def run_case(query, pool, count, predict, physical, *, order=0):
    """Only share identical review input/output, never a delivery decision."""
    matched.require(type(order) is int and 0 <= order < len(matched.POLICIES))
    before = usage(physical)
    cached, review = None, None
    arms = {}
    for policy in matched.POLICIES[order:] + matched.POLICIES[:order]:
        seen = 0

        def dispatch(text):
            nonlocal cached, review, seen
            seen += 1
            if seen == 1:
                if not text.startswith(REVIEW_PREFIX):
                    raise ValueError("unexpected review dispatch")
                if cached is None:
                    result = predict(text)
                    cached = (text, result)
                    review = dict(owner=policy, response_sha256=sha256(result[0].encode()).hexdigest())
                elif text != cached[0]:
                    raise ValueError("shared review prompt drift")
                return cached[1]
            if seen != 2 or not text.startswith(ANSWER_PREFIX):
                raise ValueError("unexpected answer dispatch")
            return predict(text)

        arm = await qa.run_matched_arm(policy, query, pool, count, dispatch)
        matched.require(arm["calls"] == seen)
        arm["review_response_sha256"] = review["response_sha256"] if seen else None
        if seen and review["owner"] == policy:
            review["dispatch"] = dict(arm["dispatches"][0])
        arms[policy] = arm
    row = dict(case_id=query["case_id"], arms=arms, review=review)
    for policy, arm in arms.items():
        matched.validate_arm(policy, arm, set(pool))
    after = usage(physical)
    matched.require({k: after[k] - before[k] for k in matched.METERS} == row_physical(row))
    return row


async def collect(queries, corpus, count, predict, physical):
    matched.require(len(queries) == 50 and set(queries) == set(corpus)
                    and not any(usage(physical).values()))
    rows, visible, logical = [], {}, Counter()
    for index, key in enumerate(sorted(queries)):
        q = queries[key]
        matched.require(q["case_id"] == key)
        pool = qa.projection(corpus[key], q["question_date"])
        visible[key] = set(pool)
        row = await run_case(q, pool, count, predict, physical,
                             order=index % len(matched.POLICIES))
        rows.append(row)
        for arm in row["arms"].values():
            logical.update({k: arm[k] for k in matched.METERS})
        print("SHARED_FROZEN_CASE", index + 1, usage(physical), flush=True)
    seal = dict(PINS, rows=rows, usage=usage(physical), logical_usage=usage(logical))
    validate_seal(seal, set(queries), visible)
    return seal, visible


async def main(prepared, weights, output):
    queries, corpus = qa.dev_inputs(prepared)
    output = matched.reserve_output(output, pins=PINS)
    count, predict, physical = qa.load_model(weights / qa.MODEL, max_calls=LIMIT)
    seal, visible = await collect(queries, corpus, count, predict, physical)
    raw = json.dumps(seal, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    with os.fdopen(os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        file.write(raw)
    digest = sha256(raw).hexdigest()
    read_seal(output, digest, set(queries), visible)
    print("SHARED_PREDICTIONS", digest, seal["usage"], seal["logical_usage"], flush=True)


if __name__ == "__main__":
    asyncio.run(main(*map(Path, sys.argv[1:])))
