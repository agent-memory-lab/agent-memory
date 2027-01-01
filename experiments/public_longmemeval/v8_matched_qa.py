"""R12-E independent blind prediction seal; no evaluator labels or model credentials.

Explicit opt-in only. A guarded proposal is not a delivered answer or an
entailment proof. The previous R12-D CLI and prediction schema remain separate.
"""
import asyncio
from collections import Counter
from hashlib import sha256
import json
import math
import os
import re
from pathlib import Path
import sys

from . import v8_active_qa as qa

POLICIES = qa.MATCHED_POLICIES
METERS = ("calls", "input", "output")
LIMIT = 300
PINS = dict(dataset=qa.DATASET_SHA256, revision=qa.REVISION, weight_sha=qa.WEIGHTS,
            template_sha=qa.TEMPLATE, seed=20261225, initial_limit=qa.INITIAL,
            input_limit=qa.INPUT, output_limit=qa.OUTPUT,
            schema="v8-matched-qa/2", call_limit=LIMIT)
RECEIPT_PINS = dict(PINS, schema="v8-matched-qa/3")
RECEIPT_FIELDS = {"call_index", "input", "output", "finish_reason",
                  "adapter_discarded", "adapter_prompt_sha256"}


def require(ok):
    if not ok:
        raise ValueError("invalid matched QA seal")


def validate_receipt(receipt, index, inp, out, digest):
    need = require
    need(type(receipt) is dict and set(receipt) == RECEIPT_FIELDS
         and type(receipt["call_index"]) is int and receipt["call_index"] == index
         and type(receipt["input"]) is int and receipt["input"] == inp
         and type(receipt["output"]) is int and receipt["output"] == out
         and receipt["finish_reason"] in ("stop", "length", "other")
         and type(receipt["adapter_discarded"]) is bool
         and receipt["adapter_discarded"] == (receipt["finish_reason"] != "stop")
         and receipt["adapter_prompt_sha256"] == digest)


def number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def source_ids(value, visible=None):
    require(type(value) is list and all(type(x) is str and x for x in value))
    keys = set(value)
    require(len(keys) == len(value) and (visible is None or keys <= visible))
    return keys


def answer_fields(item, sent, *, proposal=False):
    status = item["status"]
    require(status in (("hypothesis", "abstain", "invalid") if proposal else
                       ("hypothesis", "abstain", "invalid", "partial")))
    value = item["private_answer"]
    require(type(value) is str and len(value.encode()) <= 8192)
    cited = source_ids(item["cited"], sent)
    require(bool(cited) == (status == "hypothesis"))
    require(bool(value.strip()) == (status == "hypothesis"))
    if status != "hypothesis":
        require(not value)
    return status


def validate_arm(policy, item, visible=None):
    require(item["policy"] == policy and policy in POLICIES)
    calls, inp, out = (item[k] for k in METERS)
    require(all(type(x) is int for x in (calls, inp, out, item["probes"], item["scanned"])))
    require(0 <= calls <= 2 and calls <= inp <= qa.INPUT * calls
            and 0 <= out <= qa.OUTPUT * calls and 0 <= item["probes"] <= 1
            and item["scanned"] >= 0 and number(item["ms"]) and number(item["retrieval_ms"])
            and item["retrieval_ms"] <= item["ms"])
    steps = item["dispatches"]
    require(type(steps) is list and len(steps) == calls
            and [d["stage"] for d in steps] == ["review", "answer"][:calls])
    for step in steps:
        require(type(step["input"]) is int and 1 <= step["input"] <= qa.INPUT
                and type(step["output"]) is int and 0 <= step["output"] <= qa.OUTPUT
                and number(step["ms"]) and step["ms"] <= item["ms"]
                and type(step.get("prompt_sha256")) is str
                and re.fullmatch(r"[0-9a-f]{64}", step["prompt_sha256"]) is not None)
    require(sum(s["input"] for s in steps) == inp and sum(s["output"] for s in steps) == out)
    initial = source_ids(item["initial"], visible)
    sent = source_ids(item["sent"], visible)
    anchors = source_ids(item["anchors"], initial)
    require(item["state"] in ("unknown", "sufficient", "missing", "conflict"))
    require(not anchors if item["state"] == "unknown" else
            len(anchors) >= 2 if item["state"] == "conflict" else
            bool(anchors) if item["state"] == "sufficient" else True)
    require(not sent or (calls == 2 and item["sent"][:len(item["initial"])] == item["initial"]))
    require(item["probes"] or not sent or sent == initial)
    if policy == "review_only":
        require(item["probes"] == 0)
    if item["probes"]:
        require(item["state"] in (("missing", "conflict", "sufficient") if policy == "fixed_probe"
                                  else ("missing", "conflict")))
    status = answer_fields(item, sent)
    proposed = item["proposal"]
    recovery = item["recovery"]
    require(recovery in (None, "review_invalid", "no_new_evidence"))
    if recovery == "review_invalid":
        require(item["state"] == "unknown" and not item["probes"])
    if recovery == "no_new_evidence":
        require(policy == "fixed_probe" and item["state"] == "sufficient" and item["probes"] == 1)
    if recovery is not None:
        require(status not in ("hypothesis", "abstain"))
    if proposed is not None:
        require(calls == 2 and bool(sent))
        answer_fields(proposed, sent, proposal=True)
    if status in ("hypothesis", "abstain"):
        require(calls == 2 and proposed is not None
                and all(item[k] == proposed[k] for k in ("status", "private_answer", "cited")))
    if status == "hypothesis":
        require(item["stop"] == "answered")
        if item["state"] == "conflict":
            require(anchors <= set(item["cited"]))
        if item["probes"]:
            require(bool(set(item["cited"]) - initial))
    if status == "abstain":
        require(item["stop"] == "abstain")


def validate_seal(seal, cohort, visible_by_case=None):
    """Check all arms and the physical receipt ledger before any scoring.

    An independent evaluator supplies its own visible occurrence sets after
    verifying the frozen cohort. No source text or answer is printed here.
    """
    observed = seal.get("schema") == RECEIPT_PINS["schema"]
    pins = RECEIPT_PINS if observed else PINS
    require(all(seal.get(k) == v for k, v in pins.items()))
    rows = seal["rows"]
    require(len(cohort) == len(rows) == 50 and {r["case_id"] for r in rows} == set(cohort))
    if visible_by_case is not None:
        require(set(visible_by_case) == set(cohort))
    total = Counter()
    if observed:
        require([r["case_id"] for r in rows] == sorted(cohort))
    for index, row in enumerate(rows):
        arms = row["arms"]
        require(set(arms) == set(POLICIES))
        visible = None if visible_by_case is None else visible_by_case[row["case_id"]]
        start = index % len(POLICIES)
        for policy in POLICIES[start:] + POLICIES[:start]:
            item = arms[policy]
            validate_arm(policy, item, visible)
            require(("physical_receipts" in item) == observed)
            if observed:
                bound = item["physical_receipts"]
                require(type(bound) is list and len(bound) == item["calls"])
                for offset, (receipt, step) in enumerate(zip(bound, item["dispatches"]), 1):
                    validate_receipt(receipt, total["calls"] + offset, step["input"],
                                     step["output"], step["prompt_sha256"])
                    if receipt["adapter_discarded"]:
                        if step["stage"] == "review":
                            require(item["state"] == "unknown")
                        else:
                            proposal = item["proposal"]
                            require((proposal is None or proposal["status"] == "invalid")
                                    and item["status"] not in ("hypothesis", "abstain"))
            total.update({k: item[k] for k in METERS})
        require(all(arms[p]["initial"] == arms[POLICIES[0]]["initial"] for p in POLICIES))
        review = [(a["dispatches"][0]["input"], a["dispatches"][0]["prompt_sha256"])
                  if a["dispatches"] else None for a in arms.values()]
        require(len(set(review)) == 1)
    require(set(seal["usage"]) == set(METERS)
            and all(type(seal["usage"][k]) is int and seal["usage"][k] == total[k] for k in METERS)
            and 0 < total["calls"] <= LIMIT)
    return rows


def read_seal(path, digest, cohort, visible_by_case=None):
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == digest)
    seal = json.loads(raw)
    validate_seal(seal, cohort, visible_by_case)
    return seal


async def collect(queries, corpus, count, predict, physical, *, receipts=None):
    require(len(queries) == 50 and set(queries) == set(corpus)
            and all(physical.get(k, 0) == 0 for k in METERS))
    require(receipts is None or (type(receipts) is list and not receipts))
    rows, visible = [], {}
    for index, key in enumerate(sorted(queries)):
        q = queries[key]
        require(q["case_id"] == key)
        pool = qa.projection(corpus[key], q["question_date"])
        visible[key] = set(pool)
        order = index % len(POLICIES)
        arms = {}
        for policy in POLICIES[order:] + POLICIES[:order]:
            bound = []

            def dispatch(prompt):
                before = {k: physical.get(k, 0) for k in METERS}
                require(before["calls"] < LIMIT)
                if receipts is not None:
                    require(len(receipts) == before["calls"])
                raw, inp, out = predict(prompt)
                require({k: physical.get(k, 0) - before[k] for k in METERS}
                        == dict(calls=1, input=inp, output=out))
                if receipts is not None:
                    require(len(receipts) == before["calls"] + 1)
                    receipt = receipts[-1]
                    validate_receipt(receipt, before["calls"] + 1, inp, out,
                                     sha256(prompt.encode()).hexdigest())
                    require(not receipt["adapter_discarded"] or raw == "INVALID")
                    bound.append(dict(receipt))
                return raw, inp, out

            arm = await qa.run_matched_arm(policy, q, pool, count, dispatch)
            if receipts is not None:
                arm["physical_receipts"] = bound
            arms[policy] = arm
        rows.append(dict(case_id=key, arms=arms))
        print("MATCHED_FROZEN_CASE", index + 1, {k: physical[k] for k in METERS}, flush=True)
    pins = RECEIPT_PINS if receipts is not None else PINS
    if receipts is not None:
        require(len(receipts) == physical.get("calls", 0))
    seal = dict(pins, rows=rows, usage={k: physical[k] for k in METERS})
    validate_seal(seal, set(queries), visible)
    return seal, visible


def reserve_output(output, *, pins=PINS):
    """Claim the exact output path before model initialization, even on failure.

    The marker is retained for audit. This is a shared-filesystem local
    reservation, not a global cross-runner budget lock.
    """
    output = output.resolve()
    marker = output.with_name(output.name + ".attempted")
    if output.exists():
        raise FileExistsError("matched prediction already exists")
    with os.fdopen(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        file.write(json.dumps(pins, sort_keys=True).encode())
        file.flush()
        os.fsync(file.fileno())
    if output.exists():
        raise FileExistsError("matched prediction already exists")
    return output


async def main(prepared, weights, output):
    queries, corpus = qa.dev_inputs(prepared)
    output = reserve_output(output, pins=RECEIPT_PINS)
    receipts = []
    count, predict, physical = qa.load_model(weights / qa.MODEL, max_calls=LIMIT,
                                             receipt_observer=receipts.append)
    seal, visible = await collect(queries, corpus, count, predict, physical, receipts=receipts)
    raw = json.dumps(seal, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    # Do not overwrite or publicly export a private frozen prediction.
    with os.fdopen(os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        file.write(raw)
        file.flush()
        os.fsync(file.fileno())
    digest = sha256(raw).hexdigest()
    read_seal(output, digest, set(queries), visible)
    print("MATCHED_PREDICTIONS", digest, seal["usage"], flush=True)


if __name__ == "__main__":
    asyncio.run(main(*map(Path, sys.argv[1:])))
