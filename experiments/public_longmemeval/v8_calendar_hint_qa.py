"""R6d: fixed original packet, conditional calendar hints, actual Reader QA.

This is a diagnostic of calendar assistance, not semantic event verification.
No new retrieval, gold routing, source rewriting, or production authorization.
The original 512-token packet is preserved; both prompts fit a 1024-token
ceiling, but the hint arm consumes additional tokens. No equal-cost claim.
"""
import argparse
import json
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

from . import v8_active_qa as qa
from . import v8_active_score as original
from . import v8_fixed_reader_preflight as fixed
from . import v8_fixed_reader_qa as fixed_qa
from . import v8_reader_oracle_qa as private
from . import v8_relative_time_candidates as calendar
from . import v8_shared_shard as shards
from . import v8_source_support_batch as batch

LIMIT = 1024
POLICY = "fixed-packet-calendar-hints/1"
RULE = (" Calendar candidates are conditional calculations assuming the source-local day "
        "and Monday week start. They are NOT event facts or new sources. Use a candidate "
        "only if its exact original expression refers to the requested speaker and event, "
        "the reference day is appropriate, and the original evidence supports the event "
        "rather than a plan, quotation, negation or superseded claim. Cite original sources "
        "only. If uncertain, ignore the candidate or abstain.")
require = fixed.require


def prompt_for(row, expected, count):
    msg = fixed_qa.messages(row, expected)
    q = dict(case_id=row["case_id"], question=row["question"], question_date=row["date"])
    ev = row["evidence"]
    raw = qa.prompt(qa.ANSWER, q, [SimpleNamespace(occurred_at=r["date"], text=r["text"]) for r in ev])
    require(count(raw) == row["original_input"] == expected["input"]
            and fixed.digest(raw) == expected["prompt_sha256"])
    hints = []
    for i, r in enumerate(ev, 1):
        for c in calendar.candidates(r["source_id"], r["date"], r["text"]):
            if c.precision in ("day", "interval"):
                require(calendar.verify(c, r["source_id"], r["date"], r["text"]))
                hints.append([i, c.start, c.end, c.expression, c.lower, c.upper])
    if not hints:
        return raw, count(raw), 0, "no_hint"
    body = json.loads(msg[1]["content"])
    body["conditional_calendar_candidates"] = hints
    data = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    require(not qa.CONTROL.search(data))
    prompt = (f"<|im_start|>system\n{qa.ANSWER + RULE}<|im_end|>\n"
              f"<|im_start|>user\n{data}<|im_end|>\n"
              "<|im_start|>assistant\n<think>\n\n</think>\n\n")
    n = count(prompt)
    require(type(n) is int and n > 0)
    return prompt, n, len(hints), "eligible" if n <= LIMIT else "over_budget"


def all_prompts(packet, count):
    cohort = shards.official_cohort()
    expected = fixed.read_receipts(cohort)
    require(packet["schema"] == "v8-fixed-reader-packets/1"
            and packet["receipt_sha256"] == fixed.RECEIPT_SHA256
            and packet["cohort_sha"] == shards.cohort_digest(cohort)
            and packet["generation_calls"] == 0 and packet["formal_gate"] is False
            and [r["case_id"] for r in packet["rows"]] == sorted(cohort))
    return {r["case_id"]: (r, *prompt_for(r, expected[r["case_id"]], count))
            for r in packet["rows"]}


def collect(prompts, keys, predict):
    rows = []
    for key in keys:
        row, prompt, n, hints, status = prompts[key]
        receipt = (predict(prompt, n) if status == "eligible"
                   else dict(raw=None, finish="not_run", output=0, ms=0))
        rows.append(dict(case_id=key, original_prompt_sha256=row["original_prompt_sha256"],
                         prompt_sha256=fixed.digest(prompt), input=n, hint_count=hints,
                         calendar_status=status,
                         response_sha256=fixed.digest(receipt["raw"]) if receipt["raw"] is not None else None,
                         **receipt))
    return rows


def verify_rows(rows, prompts, keys):
    require([r["case_id"] for r in rows] == list(keys))
    for r in rows:
        row, prompt, n, hints, status = prompts[r["case_id"]]
        require(r["original_prompt_sha256"] == row["original_prompt_sha256"]
                and r["prompt_sha256"] == fixed.digest(prompt) and r["input"] == n
                and r["hint_count"] == hints and r["calendar_status"] == status
                and type(r["output"]) is int and 0 <= r["output"] <= qa.OUTPUT
                and type(r["ms"]) in (int, float) and 0 <= r["ms"] < float("inf"))
        if status != "eligible":
            require(r["finish"] == "not_run" and r["raw"] is None
                    and r["response_sha256"] is None and r["output"] == 0 and r["ms"] == 0)
        else:
            require(r["finish"] in ("stop", "length", "other") and type(r["raw"]) is str
                    and r["response_sha256"] == fixed.digest(r["raw"])
                    and (r["finish"] == "stop" or r["raw"] == "INVALID"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("collect", "export"))
    parser.add_argument("packets", type=Path)
    parser.add_argument("weights", type=Path)
    parser.add_argument("prediction", type=Path)
    parser.add_argument("--shard", type=int, required=True, choices=(0, 1))
    parser.add_argument("--digest")
    parser.add_argument("--data", type=Path)
    parser.add_argument("--batch", type=Path)
    a = parser.parse_args()
    cohort = shards.official_cohort()
    keys = shards.partition(cohort, a.shard)
    packet = fixed_qa.sealed(a.packets, fixed_qa.PACKET_SHA)
    receipts = []
    count, run, meter = qa.load_model(a.weights / qa.MODEL,
                                    max_calls=100 if a.mode == "collect" else 0,
                                    receipt_observer=receipts.append)
    prompts = all_prompts(packet, count)
    pins = dict(schema=POLICY, packet_sha=fixed_qa.PACKET_SHA,
                cohort_sha=shards.cohort_digest(cohort), shard=a.shard,
                revision=qa.REVISION, weight_sha=qa.WEIGHTS, template_sha=qa.TEMPLATE,
                input_limit=LIMIT, output_limit=qa.OUTPUT, seed=20261225,
                calendar_policy=calendar.POLICY, formal_gate=False)
    if a.mode == "collect":
        require(a.digest is None and a.data is None and a.batch is None)
        def predict(prompt, n):
            require(meter["calls"] < len(keys) <= 25 and 0 < n <= LIMIT)
            t = perf_counter()
            raw, inp, out = run(prompt)
            require(inp == n and len(receipts) == meter["calls"]
                    and receipts[-1]["call_index"] == meter["calls"]
                    and receipts[-1]["input"] == inp and receipts[-1]["output"] == out)
            return dict(raw=raw, finish=receipts[-1]["finish_reason"], output=out,
                        ms=1000 * (perf_counter() - t))
        rows = collect(prompts, keys, predict)
        verify_rows(rows, prompts, keys)
        used = fixed_qa.usage(rows)
        require(all(used[k] == meter[k] for k in used))
        seal = dict(pins, rows=rows, usage=used)
        print("CALENDAR_HINT_PREDICTIONS", a.shard, private.write_private(a.prediction, seal),
              used, {s:sum(r["calendar_status"] == s for r in rows)
                     for s in ("eligible", "no_hint", "over_budget")}, flush=True)
    else:
        require(a.digest is not None and a.data is not None and a.batch is not None)
        seal = fixed_qa.sealed(a.prediction, a.digest)
        require(all(seal.get(k) == v for k,v in pins.items()))
        verify_rows(seal["rows"], prompts, keys)
        require(seal["usage"] == fixed_qa.usage(seal["rows"]) and not any(meter.values()))
        data = original._sealed(a.data, original.DATASET_SHA256)
        # Reuse the identical single-arm independent scoring handoff. Its raw
        # evidence views never include the calendar hints. Annotate skipped rows.
        old_shape = {k:v[:3] for k,v in prompts.items()}
        value = fixed_qa.judge_batch(seal, old_shape, data, a.digest, cohort)
        for out, r in zip(value["rows"], seal["rows"], strict=True):
            require(out["case_id"] == r["case_id"])
            arm = out["arms"][fixed_qa.ARM]
            arm.update(calendar_status=r["calendar_status"], hint_count=r["hint_count"],
                       input_fit=r["input"] <= LIMIT)
        batch.validate(value, arms=(fixed_qa.ARM,))
        print("CALENDAR_HINT_JUDGE_BATCH", a.shard, private.write_private(a.batch, value),
              len(value["requests"]), flush=True)


if __name__ == "__main__":
    main()
