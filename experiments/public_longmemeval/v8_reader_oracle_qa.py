"""R12-H/I: isolated direct-only oracle Reader diagnostic.

The evaluator exports only frozen development source coordinates, not answers.
This experiment is intentionally labelled, never a blind retriever or formal QA.
Refusal cases and unavailable evidence are not inferred or scored as refusals.
"""
import argparse
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from time import perf_counter

from . import v8_active_qa as qa
from . import v8_active_score as original
from . import v8_matched_qa as matched
from . import v8_matched_score as scoring
from . import v8_reader_diagnostic as probe
from . import v8_reader_oracle_preflight as oracle

LIMIT = 41
PINS = dict(matched.PINS, schema="v8-oracle-direct/1", call_limit=LIMIT)
PLAN_SCHEMA = "v8-oracle-coordinate-plan/1"
need = matched.require


def cohort():
    pins = original.verify_protocol(original.PROTOCOL_DIR)["artifacts"]
    f = "development.case-ids.json"
    return set(original._sealed(original.PROTOCOL_DIR / f, pins[f]))


def coordinate_plan(data, keys):
    labels = oracle.coordinates(data, keys)
    plan = dict(schema=PLAN_SCHEMA, dataset=original.DATASET_SHA256,
                required={k: sorted(v) for k, v in labels.items() if v is not None})
    validate_plan(plan, keys)
    return plan


def validate_plan(plan, keys):
    need(set(plan) == {"schema", "dataset", "required"}
         and plan["schema"] == PLAN_SCHEMA and plan["dataset"] == original.DATASET_SHA256
         and len(keys) == 50 and len(plan["required"]) == 44
         and set(plan["required"]) <= set(keys))
    total = 0
    for ids in plan["required"].values():
        need(type(ids) is list and ids == sorted(ids) and 0 < len(ids) <= 24)
        total += len(matched.source_ids(ids))
    need(total == 79)
    return plan["required"]


def write_private(path, value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        file.write(raw)
        file.flush()
        os.fsync(file.fileno())
    return sha256(raw).hexdigest()


def validate_seal(seal, plan, keys):
    required = validate_plan(plan, keys)
    need(all(seal.get(k) == v for k, v in PINS.items()))
    rows = seal["rows"]
    need(len(rows) == 44 and {r["case_id"] for r in rows} == set(required))
    counts, total = Counter(), Counter()
    for r in rows:
        key, status = r["case_id"], r["status"]
        need(r["delivery_status"] == "partial" and status in ("ready", "not_visible"))
        counts[status] += 1
        if status != "ready":
            need(r["packet"] == [] and r["proposal"] is None)
            continue
        sent = matched.source_ids(r["packet"])
        need(sent == set(required[key]))
        a = r["proposal"]
        matched.answer_fields(a, sent, proposal=True)
        need(type(a["calls"]) is int and a["calls"] == 1
             and type(a["input"]) is int and 0 < a["input"] <= qa.INPUT
             and type(a["output"]) is int and 0 <= a["output"] <= qa.OUTPUT
             and matched.number(a["ms"]))
        need(all(type(a.get(k)) is str and re.fullmatch(r"[a-f0-9]{64}", a[k])
                 for k in ("prompt_sha256", "response_sha256")))
        total.update({k: a[k] for k in matched.METERS})
    need(counts == {"ready": LIMIT, "not_visible": 3}
         and set(seal["usage"]) == set(matched.METERS)
         and all(type(seal["usage"][k]) is int and seal["usage"][k] == total[k]
                 for k in matched.METERS) and total["calls"] == LIMIT)
    return rows


def collect(queries, corpus, plan, count, predict, physical):
    need(set(queries) == set(corpus) and all(physical.get(k, 0) == 0 for k in matched.METERS))
    required = validate_plan(plan, set(queries))
    # Freeze all admissible packets before the first generation, reproducing H's
    # both-template feasibility gate even though only Direct is executed.
    packets = {}
    for key in sorted(required):
        q = queries[key]
        need(q["case_id"] == key)
        pool = qa.projection(corpus[key], q["question_date"])
        ids = required[key]
        if not set(ids) <= pool.keys():
            packets[key] = {"status": "not_visible"}
        else:
            ordered = sorted(ids, key=lambda k: (datetime.fromisoformat(pool[k].occurred_at), k))
            packets[key] = probe.prepare_packet(q, pool, ordered, count)
    need(Counter(p["status"] for p in packets.values()) == {"ready": LIMIT, "not_visible": 3})
    rows = []
    for key, packet in packets.items():
        row = dict(case_id=key, status=packet["status"], packet=[], proposal=None,
                   delivery_status="partial")
        if packet["status"] == "ready":
            need(physical.get("calls", 0) < LIMIT)
            prompt, expected = packet["requests"]["direct"]
            before = {k: physical.get(k, 0) for k in matched.METERS}
            t = perf_counter()
            raw, inp, out = predict(prompt)
            elapsed = 1000 * (perf_counter() - t)
            need(type(raw) is str and type(inp) is int and inp == expected
                 and type(out) is int and 0 <= out <= qa.OUTPUT
                 and {k: physical.get(k, 0) - before[k] for k in matched.METERS}
                 == dict(calls=1, input=inp, output=out))
            row["packet"] = list(packet["keys"])
            row["proposal"] = dict(probe.proposal(raw, packet["keys"]), calls=1, input=inp,
                                   output=out, ms=elapsed, prompt_sha256=probe.digest(prompt),
                                   response_sha256=probe.digest(raw))
        rows.append(row)
    seal = dict(PINS, rows=rows, usage={k: physical.get(k, 0) for k in matched.METERS})
    validate_seal(seal, plan, set(queries))
    return seal


def evaluate(seal, plan, keys, data, judge=None):
    need(plan == coordinate_plan(data, keys))
    rows = validate_seal(seal, plan, keys)
    truth = {"case-" + original.stable(g["question_id"])[:24]: g for g in data
             if "case-" + original.stable(g["question_id"])[:24] in plan["required"]}
    need(set(truth) == set(plan["required"]))
    # Validate all rows independently before any judge invocation.
    for r in rows:
        visible = original._visible(truth[r["case_id"]])
        complete = set(plan["required"][r["case_id"]]) <= visible
        need(complete == (r["status"] == "ready"))
    report = []
    for r in rows:
        key, a = r["case_id"], r["proposal"]
        g = truth[key]
        out = dict(case_id=key, category=g["question_type"], packet_status=r["status"],
                   proposal_status=a["status"] if a else "absent")
        if a:
            out.update({k: a[k] for k in (*matched.METERS, "ms")})
            out["all_labelled_cited"] = int(set(r["packet"]) <= set(a["cited"]))
        if judge is not None:
            verdict = "no_delivery"
            if a and a["status"] in ("hypothesis", "abstain"):
                value = a["private_answer"] if a["status"] == "hypothesis" else "ABSTAIN"
                try:
                    yes, valid = judge((g["question_type"], g["question"], g["answer"],
                                        value, False, None), "official")
                except ValueError as exc:
                    if str(exc) not in ("calibration allowance exceeded", "reserved control token"):
                        raise
                    yes, valid = None, "unresolved"
                verdict = ("yes" if yes else "no") if valid == "valid" and type(yes) is bool else "unresolved"
            out["verdict"] = verdict
        report.append(out)
    return report


def summarize(rows, usage, judge_usage=None):
    ready = [r for r in rows if r["packet_status"] == "ready"]
    counts = Counter(r["proposal_status"] for r in ready)
    result = dict(schema=PINS["schema"], dataset=original.DATASET_SHA256,
                  eligible=LIMIT, answerable=44, excluded_invisible=3, excluded_refusal=6,
                  proposal_status=dict(counts), reader_usage=usage, judge_usage=judge_usage,
                  formal_gate=False, qa_accuracy=None, actual_cost=None)
    if judge_usage is not None:
        need(judge_usage["requested"] <= LIMIT)
        verdicts = Counter(r["verdict"] for r in ready)
        result["diagnostic_verdicts"] = dict(verdicts)
        result["diagnostic_yes_eligible"] = verdicts["yes"]
        result["diagnostic_yes_all_labelled_cited"] = sum(
            r["verdict"] == "yes" and r["all_labelled_cited"] for r in ready)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("data", type=Path)
    p.add_argument("plan", type=Path)
    p = sub.add_parser("collect")
    for name in ("prepared", "weights", "plan", "prediction"):
        p.add_argument(name, type=Path)
    p.add_argument("plan_sha")
    p = sub.add_parser("score")
    for name in ("data", "plan", "prediction"):
        p.add_argument(name, type=Path)
    p.add_argument("plan_sha")
    p.add_argument("prediction_sha")
    p.add_argument("--upstream", type=Path)
    p.add_argument("--judge-weights", type=Path)
    args = parser.parse_args()
    keys = cohort()
    if args.mode == "prepare":
        plan = coordinate_plan(original._sealed(args.data, original.DATASET_SHA256), keys)
        print("ORACLE_DIRECT_PLAN", write_private(args.plan, plan), flush=True)
        return
    plan = original._sealed(args.plan, args.plan_sha)
    validate_plan(plan, keys)
    if args.mode == "collect":
        queries, corpus = qa.dev_inputs(args.prepared)
        need(set(queries) == keys)
        output = matched.reserve_output(args.prediction, pins=PINS)
        count, predict, physical = qa.load_model(args.weights / qa.MODEL, max_calls=150)
        seal = collect(queries, corpus, plan, count, predict, physical)
        print("ORACLE_DIRECT_PREDICTIONS", write_private(output, seal), seal["usage"], flush=True)
        return
    need((args.upstream is None) == (args.judge_weights is None))
    seal = original._sealed(args.prediction, args.prediction_sha)
    validate_seal(seal, plan, keys)
    data = original._sealed(args.data, original.DATASET_SHA256)
    judge = scoring.pinned_judge(args.upstream, args.judge_weights) if args.upstream is not None else None
    rows = evaluate(seal, plan, keys, data, judge)
    ledger = judge.ledger() if judge is not None else None
    result = summarize(rows, seal["usage"], ledger)
    # No coordinates, raw answers, or prompts are emitted.
    for row in rows:
        print("ORACLE_DIRECT_VERDICT" if judge else "ORACLE_DIRECT_COVERAGE",
              json.dumps(row, allow_nan=False), flush=True)
    result.update(plan_sha=args.plan_sha, prediction_sha=args.prediction_sha)
    print("ORACLE_DIRECT_RESULT" if judge else "ORACLE_DIRECT_CONTROL",
          json.dumps(result, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
