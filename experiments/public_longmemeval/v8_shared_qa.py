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


# Only the adapter's sanitized receipt fields are accepted. The binding is
# reconstructed from the independent logical dispatch ledger, not the model.
RECEIPT_FIELDS = ("call_index", "input", "output", "finish_reason", "adapter_discarded")


def bind_receipts(row, receipts, offset, *, independent_prompt=False):
    """Bind the physical sequence to a review owner and distinct answer arms.

    The REVIEW is performed once; all three logical review dispatches refer
    to that same call. The rotation comes from the owner, not dict order
    (which can change when the private prediction is serialized).
    """
    physical = row_physical(row)
    expected = []
    review = row["review"]
    if review is not None:
        owner = review["owner"]
        expected.append((owner, list(matched.POLICIES), review["dispatch"]))
        start = matched.POLICIES.index(owner)
        for policy in matched.POLICIES[start:] + matched.POLICIES[:start]:
            steps = row["arms"][policy]["dispatches"]
            if len(steps) == 2:
                expected.append((policy, [policy], steps[1]))
    matched.require(type(offset) is int and offset >= 0 and
                    type(receipts) is list and
                    len(receipts) == len(expected) == physical["calls"])
    bound = []
    for index, (receipt, (owner, consumers, step)) in enumerate(zip(receipts, expected), offset + 1):
        fields = set(RECEIPT_FIELDS) | ({"adapter_prompt_sha256"} if independent_prompt else set())
        matched.require(type(receipt) is dict and set(receipt) == fields
                        and type(receipt["call_index"]) is int and receipt["call_index"] == index
                        and type(receipt["input"]) is int and receipt["input"] == step["input"]
                        and type(receipt["output"]) is int and receipt["output"] == step["output"]
                        and receipt["finish_reason"] in ("stop", "length", "other")
                        and type(receipt["adapter_discarded"]) is bool
                        and receipt["adapter_discarded"] == (receipt["finish_reason"] != "stop"))
        if independent_prompt:
            matched.require(receipt["adapter_prompt_sha256"] == step["prompt_sha256"])
        bound.append(dict(receipt, stage=step["stage"], owner=owner, consumers=consumers,
                          prompt_sha256=step["prompt_sha256"]))
    return bound


def validate_receipt_rows(rows, *, observed, independent_prompt=False):
    """Old seals have no adapter observations; new seals require all of them."""
    offset = 0
    for row in rows:
        matched.require(("physical_receipts" in row) == observed)
        if observed:
            bound = row["physical_receipts"]
            matched.require(type(bound) is list and all(
                type(r) is dict and set(RECEIPT_FIELDS) <= set(r) for r in bound))
            fields = set(RECEIPT_FIELDS) | ({"adapter_prompt_sha256"} if independent_prompt else set())
            matched.require(all(fields <= set(r) for r in bound))
            raw = [{k: r[k] for k in fields} for r in bound]
            matched.require(bound == bind_receipts(row, raw, offset,
                                                  independent_prompt=independent_prompt))
        offset += row_physical(row)["calls"]


def receipt_diagnostic(row):
    """Publish only counts, completion state and parsed outcome categories."""
    return dict(case_id=row["case_id"], receipts=[
        {k: v for k, v in r.items() if k not in ("prompt_sha256", "adapter_prompt_sha256")}
        for r in row["physical_receipts"]], arms={
        p: dict(state=a["state"], recovery=a["recovery"], stop=a["stop"],
                proposal_status=a["proposal"]["status"] if a["proposal"] is not None else None,
                delivery_status=a["status"])
        for p, a in row["arms"].items()})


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


async def run_case(query, pool, count, predict, physical, *, order=0, receipts=None,
                   independent_prompt=False):
    """Only share identical review input/output, never a delivery decision."""
    matched.require(type(order) is int and 0 <= order < len(matched.POLICIES))
    before = usage(physical)
    matched.require(not independent_prompt or receipts is not None)
    if receipts is not None:
        matched.require(type(receipts) is list and len(receipts) == before["calls"])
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
    if receipts is not None:
        matched.require(len(receipts) == after["calls"])
        row["physical_receipts"] = bind_receipts(row, receipts[before["calls"]:], before["calls"],
                                                  independent_prompt=independent_prompt)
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
