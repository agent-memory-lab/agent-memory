"""R12-J isolated, matched two-call Oracle Reader diagnostic.

The first comparison fixes arithmetic off. Source coordinates are evaluator
selected; this is not a blind retrieval result. No labels enter the Reader.
"""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import re

from . import v8_reader_oracle_qa as oracle
from . import v8_reader_notes as notes
from . import v8_reader_diagnostic as probe
from . import v8_matched_qa as matched
from . import v8_matched_score as scoring
from . import v8_active_score as original
from . import v8_active_qa as qa

LIMIT = 164
PINS = dict(matched.PINS, schema="v8-oracle-notes/1", call_limit=LIMIT,
            calculate=False)
need = matched.require


def preflight(queries, corpus, plan, count):
    need(set(queries) == set(corpus))
    required = oracle.validate_plan(plan, set(queries))
    packets = {}
    for key in sorted(required):
        q = queries[key]
        need(q["case_id"] == key)
        pool = qa.projection(corpus[key], q["question_date"])
        ids = required[key]
        if not set(ids) <= pool.keys():
            packets[key] = ("not_visible", (), {})
            continue
        ordered = tuple(sorted(ids, key=lambda k: (datetime.fromisoformat(pool[k].occurred_at), k)))
        packet = probe.prepare_packet(q, pool, ordered, count)
        status = packet["status"]
        if status == "ready":
            rows = [pool[k] for k in ordered]
            sizes = [count(notes.qa.prompt(notes.NOTE, q, rows)),
                     count(notes.final_prompt(q, rows, None))]
            need(all(type(n) is int and n > 0 for n in sizes))
            if max(sizes) > qa.INPUT:
                status = "over_budget"
        packets[key] = (status, ordered if status != "not_visible" else (), pool)
    counts = Counter(p[0] for p in packets.values())
    need(counts["not_visible"] == 3 and counts["ready"] + counts["over_budget"] == 41)
    return packets


def validate_seal(seal, plan, keys):
    required = oracle.validate_plan(plan, keys)
    need(all(seal.get(k) == v for k, v in PINS.items()))
    rows = seal["rows"]
    need(len(rows) == 44 and [r["case_id"] for r in rows] == sorted(required))
    counts, total = Counter(), Counter()
    for row in rows:
        status = row["status"]
        counts[status] += 1
        need(row["delivery_status"] == "partial" and status in
             ("ready", "not_visible", "over_budget"))
        sent = matched.source_ids(row["packet"])
        arms = row["arms"]
        need(sent == (set() if status == "not_visible" else set(required[row["case_id"]])))
        if status != "ready":
            need(not arms)
            continue
        need(set(arms) == set(notes.ARMS))
        for name, a in arms.items():
            matched.answer_fields(a, sent, proposal=True)
            steps = (a["first"], a["second"])
            for step in steps:
                need(type(step["calls"]) is int and step["calls"] == 1
                     and type(step["input"]) is int and 0 < step["input"] <= qa.INPUT
                     and type(step["output"]) is int and 0 <= step["output"] <= qa.OUTPUT
                     and matched.number(step["ms"]))
                need(all(type(step.get(k)) is str and re.fullmatch(r"[a-f0-9]{64}", step[k])
                         for k in ("prompt_sha256", "response_sha256")))
            need(all(type(a[k]) is int and a[k] == sum(s[k] for s in steps)
                     for k in matched.METERS))
            need(matched.number(a["ms"]) and abs(a["ms"] - sum(s["ms"] for s in steps)) < 1e-6)
            allowed = ("bound", "empty", "invalid") if name == "notes" else (
                "hypothesis", "abstain", "invalid")
            need(a["intermediate_status"] in (*allowed, "budget_fallback"))
            total.update({k: a[k] for k in matched.METERS})
        need(arms["repeat"]["first"]["prompt_sha256"] != arms["notes"]["first"]["prompt_sha256"])
    need(counts["not_visible"] == 3 and counts["ready"] + counts["over_budget"] == 41)
    need(set(seal["usage"]) == set(matched.METERS)
         and all(type(seal["usage"][k]) is int and seal["usage"][k] == total[k]
                 for k in matched.METERS)
         and total["calls"] == 4 * counts["ready"] <= LIMIT)
    return rows


def collect(queries, corpus, plan, count, predict, physical):
    need(all(physical.get(k, 0) == 0 for k in matched.METERS))
    packets = preflight(queries, corpus, plan, count)
    rows, ready_index = [], 0
    def bounded(prompt):
        need(physical.get("calls", 0) < LIMIT)
        return predict(prompt)
    for key, (status, ordered, pool) in packets.items():
        row = dict(case_id=key, status=status, packet=list(ordered), arms={},
                   delivery_status="partial")
        if status == "ready":
            result = notes.run_pair(queries[key], pool, ordered, count, bounded,
                                    physical, calculate=False, reverse=bool(ready_index % 2))
            need(result["status"] == "ready")
            row["arms"] = result["arms"]
            ready_index += 1
        rows.append(row)
    seal = dict(PINS, rows=rows, usage={k: physical.get(k, 0) for k in matched.METERS})
    validate_seal(seal, plan, set(queries))
    return seal


def evaluate(seal, plan, keys, data, judge=None):
    need(plan == oracle.coordinate_plan(data, keys))
    rows = validate_seal(seal, plan, keys)
    truth = {"case-" + original.stable(g["question_id"])[:24]: g for g in data
             if "case-" + original.stable(g["question_id"])[:24] in plan["required"]}
    need(set(truth) == set(plan["required"]))
    for row in rows:
        key = row["case_id"]
        complete = set(plan["required"][key]) <= original._visible(truth[key])
        need(complete == (row["status"] != "not_visible"))
    result = []
    for row in rows:
        g = truth[row["case_id"]]
        out = dict(case_id=row["case_id"], category=g["question_type"],
                   packet_status=row["status"], arms={})
        cache = {}
        for name, a in row["arms"].items():
            item = {k: a[k] for k in (*matched.METERS, "ms", "intermediate_status")}
            item["proposal_status"] = a["status"]
            item["all_labelled_cited"] = int(set(row["packet"]) <= set(a["cited"]))
            if judge is not None:
                verdict = "no_delivery"
                if a["status"] in ("hypothesis", "abstain"):
                    value = a["private_answer"] if a["status"] == "hypothesis" else "ABSTAIN"
                    pair = (a["status"], value)
                    if pair not in cache:
                        try:
                            yes, valid = judge((g["question_type"], g["question"], g["answer"],
                                                value, False, None), "official")
                        except ValueError as exc:
                            if str(exc) not in ("calibration allowance exceeded", "reserved control token"):
                                raise
                            yes, valid = None, "unresolved"
                        cache[pair] = ("yes" if yes else "no") if valid == "valid" and type(yes) is bool else "unresolved"
                    verdict = cache[pair]
                item["verdict"] = verdict
            out["arms"][name] = item
        result.append(out)
    return result


def summarize(rows, usage, judge_usage=None):
    ready = [r for r in rows if r["packet_status"] == "ready"]
    result = dict(schema=PINS["schema"], answerable=44, excluded_refusal=6,
                  packet_status=dict(Counter(r["packet_status"] for r in rows)),
                  reader_usage=usage, judge_usage=judge_usage, formal_gate=False,
                  qa_accuracy=None, actual_cost=None, arms={})
    for name in notes.ARMS:
        arms = [r["arms"][name] for r in ready]
        times = sorted(a["ms"] for a in arms)
        a = dict(usage={k: sum(x[k] for x in arms) for k in matched.METERS},
                 proposal_status=dict(Counter(x["proposal_status"] for x in arms)),
                 intermediate_status=dict(Counter(x["intermediate_status"] for x in arms)),
                 reader_ms_p50=times[(len(times)-1)//2] if times else None,
                 reader_ms_p95=times[(95*len(times)+99)//100-1] if times else None)
        if judge_usage is not None:
            a["diagnostic_verdicts"] = dict(Counter(x["verdict"] for x in arms))
            a["yes_and_all_cited"] = sum(x["verdict"] == "yes" and x["all_labelled_cited"] for x in arms)
        result["arms"][name] = a
    if judge_usage is not None:
        need(judge_usage["requested"] <= 2 * len(ready) <= 82)
        if ready:
            result["paired_proposals"] = scoring.compare(
                [r["arms"]["notes"]["verdict"] for r in ready],
                [r["arms"]["repeat"]["verdict"] for r in ready])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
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
    keys = oracle.cohort()
    plan = original._sealed(args.plan, args.plan_sha)
    oracle.validate_plan(plan, keys)
    if args.mode == "collect":
        queries, corpus = qa.dev_inputs(args.prepared)
        need(set(queries) == keys)
        output = matched.reserve_output(args.prediction, pins=PINS)
        count, predict, physical = qa.load_model(args.weights / qa.MODEL, max_calls=200)
        seal = collect(queries, corpus, plan, count, predict, physical)
        print("ORACLE_NOTES_PREDICTIONS", oracle.write_private(output, seal), seal["usage"], flush=True)
        return
    need((args.upstream is None) == (args.judge_weights is None))
    seal = original._sealed(args.prediction, args.prediction_sha)
    validate_seal(seal, plan, keys)
    data = original._sealed(args.data, original.DATASET_SHA256)
    judge = scoring.pinned_judge(args.upstream, args.judge_weights) if args.upstream is not None else None
    rows = evaluate(seal, plan, keys, data, judge)
    result = summarize(rows, seal["usage"], judge.ledger() if judge is not None else None)
    for row in rows:
        print("ORACLE_NOTES_VERDICT" if judge else "ORACLE_NOTES_COVERAGE",
              json.dumps(row, allow_nan=False), flush=True)
    result.update(plan_sha=args.plan_sha, prediction_sha=args.prediction_sha,
                  dataset=original.DATASET_SHA256)
    print("ORACLE_NOTES_RESULT" if judge else "ORACLE_NOTES_CONTROL",
          json.dumps(result, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
