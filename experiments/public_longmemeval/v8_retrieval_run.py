"""R12-K three-arm blind collection and post-freeze diagnostic evaluation.

The Reader and E5 run locally using approved pinned weights. No model download,
paid endpoint, default-policy change or production answer delivery here.
"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path

from . import v8_active_qa as qa
from . import v8_active_score as original
from . import v8_matched_qa as matched
from . import v8_matched_score as scoring
from . import v8_reader_oracle_qa as private
from . import v8_retrieval_qa as k
from . import v8_retrieval_e5 as e5

need = matched.require
ARMS = k.ARMS[:-1]


def validate_e5(seal):
    from agent_memory_local_models.e5 import MODEL_REVISION, MODEL_SHA256, TOKENIZER_SHA256

    pins = seal["e5"]
    need(pins["revision"] == MODEL_REVISION and pins["weight_sha"] == MODEL_SHA256
         and pins["tokenizer_sha"] == TOKENIZER_SHA256)
    calls, tokens = pins["max_calls"], pins["max_input"]
    need(type(calls) is int and calls > 0 and type(tokens) is int and tokens > 0)
    u = pins["usage"]
    need(all(type(v) is int and v >= 0 for v in u.values()))
    expected_cases = sum(bool(r["arms"]["e5"]["ranked"]) for r in seal["rows"])
    need(u.get("completed_cases", 0) == u.get("query_calls", 0) == expected_cases
         and u.get("query_input", 0) >= expected_cases
         and u.get("windows", 0) >= u.get("source_rows", 0) >= expected_cases
         and u.get("build_calls", 0) >= expected_cases
         and u.get("build_calls", 0) <= u.get("windows", 0) <= 8 * u.get("build_calls", 0))
    for field in ("calls", "input"):
        for kind in ("query", "build"):
            need(u.get(kind + "_attempted_" + field, 0) == u.get(kind + "_" + field, 0))
        need(u.get("attempted_" + field, 0) ==
             u.get("query_" + field, 0) + u.get("build_" + field, 0))
    need(u.get("attempted_calls", 0) <= calls and u.get("attempted_input", 0) <= tokens
         and u.get("query_input", 0) <= 512 * expected_cases
         and u.get("windows", 0) <= u.get("build_input", 0) <= 512 * u.get("windows", 0))


def collect_file(prepared, weights, e5_dir, output, *, limit, max_e5_calls, max_e5_input):
    from agent_memory_local_models.e5 import MODEL_REVISION, MODEL_SHA256, TOKENIZER_SHA256

    queries, corpus = qa.dev_inputs(prepared)
    need(set(queries) == set(corpus) == private.cohort())
    pins = k.cohort_pins(limit, False)
    semantic_pins = dict(revision=MODEL_REVISION, weight_sha=MODEL_SHA256,
                         tokenizer_sha=TOKENIZER_SHA256, max_calls=max_e5_calls,
                         max_input=max_e5_input)
    output = matched.reserve_output(output, pins=dict(pins, e5=semantic_pins))
    rank = e5.E5Ranker.pinned(e5_dir, max_calls=max_e5_calls, max_input=max_e5_input)
    count, predict, physical = qa.load_model(weights / qa.MODEL, max_calls=pins["call_limit"])
    seal = k.collect(queries, corpus, count, predict, physical, rank, limit=limit,
                     progress=lambda n, usage: print("RETRIEVAL_FROZEN_CASE", n, usage,
                                                     dict(rank.usage), flush=True))
    seal["e5"] = dict(semantic_pins, usage=dict(rank.usage))
    validate_e5(seal)
    return private.write_private(output, seal), seal["usage"], seal["e5"]["usage"]


def collect_relational_file(prepared, weights, output, *, limit):
    queries, corpus = qa.dev_inputs(prepared)
    need(set(queries) == set(corpus) == private.cohort())
    pins = k.cohort_pins(limit, False, relational=True)
    output = matched.reserve_output(output, pins=pins)
    count, predict, physical = qa.load_model(weights / qa.MODEL, max_calls=pins["call_limit"])
    seal = k.collect(queries, corpus, count, predict, physical, None, limit=limit,
                     relational=True,
                     progress=lambda n, usage: print("RELATIONAL_FROZEN_CASE", n, usage, flush=True))
    return private.write_private(output, seal), seal["usage"]


def verify(seal, queries, corpus, count, keys, data, *, relational=False):
    """Complete independent preflight before any judge invocation."""
    need(set(queries) == set(corpus) == keys and len(keys) == 50)
    rows = k.validate_seal(seal, queries, corpus, count,
                           limit=seal["input_limit"], with_rerank=False, relational=relational)
    if relational:
        need("e5" not in seal)
    else:
        validate_e5(seal)
    return truth_and_coverage(seal, keys, data)


def truth_and_coverage(seal, keys, data):
    """Evaluator-only source scope and label denominators; no model input."""
    rows = seal["rows"]
    need(len(keys) == len(rows) == 50 and [r["case_id"] for r in rows] == sorted(keys))
    truth, required = {}, {}
    for g in data:
        key = "case-" + original.stable(g["question_id"])[:24]
        if key not in keys:
            continue
        need(key not in truth)
        truth[key] = g
        refusal = "_abs" in g["question_id"]
        ids, lost = (set(), 0) if refusal else original.labelled_turn_ids(g)
        need(not lost and (refusal or bool(ids)))
        required[key] = ids
    need(set(truth) == keys and sum("_abs" in g["question_id"] for g in truth.values()) == 6
         and sum(map(len, required.values())) == 79)
    for r in rows:
        key = r["case_id"]
        visible = original._visible(truth[key])
        for a in r["arms"].values():
            need(set(a["ranked"]) <= visible and set(a["packet"]) <= visible)
    return truth, required


def verification_receipt(seal, prediction_sha, *, relational=False):
    """Bind the completed independent replay to a private same-run handoff.

    The receipt is an integrity commitment, not a proof against a malicious
    runner. Its digest must be obtained from the successful verifier step.
    """
    import re
    need(type(prediction_sha) is str and re.fullmatch(r"[a-f0-9]{64}", prediction_sha) is not None)
    pins = k.cohort_pins(seal["input_limit"], False, relational=relational)
    need(all(seal.get(f) == v for f, v in pins.items()))
    schema = "v8-relational-verified/1" if relational else "v8-retrieval-verified/1"
    return dict(schema=schema, prediction_sha=prediction_sha,
                dataset=original.DATASET_SHA256, pins=pins,
                cohort=[r["case_id"] for r in seal["rows"]])


def verify_receipt(seal, prediction_sha, receipt, keys, data, *, relational=False):
    need(receipt == verification_receipt(seal, prediction_sha, relational=relational)
         and receipt["cohort"] == sorted(keys))
    if relational:
        need("e5" not in seal)
    else:
        validate_e5(seal)
    return truth_and_coverage(seal, keys, data)


def evaluate(seal, truth, required, judge=None, *, relational=False, names=None):
    """Only call after verify. Report source coverage, not entailment."""
    names = tuple(names) if names is not None else (k.RELATED_ARMS if relational else ARMS)
    rows = []
    for row in seal["rows"]:
        key, arms = row["case_id"], row["arms"]
        g, ids = truth[key], required[key]
        refusal = "_abs" in g["question_id"]
        out = dict(case_id=key, category=g["question_type"], abstain=refusal,
                   required=len(ids), arms={})
        cache = {}
        for name in names:
            a = arms[name]
            p = a["proposal"]
            cited = set(p["cited"]) if p else set()
            diag = dict(packet_status=a["packet_status"], proposal_status=p["status"] if p else "absent",
                        ranked_hits=len(ids.intersection(a["ranked"])),
                        packed_hits=len(ids.intersection(a["packet"])), cited_hits=len(ids & cited),
                        retrieval_ms=a["retrieval_ms"], pack_ms=a["pack_ms"],
                        reader_ms=p["ms"] if p else 0,
                        **{m:p[m] if p else 0 for m in matched.METERS})
            if relational and name == "relational":
                delta = a["delta"]
                diag.update(added=len(delta["added"]), displaced=len(delta["displaced"]),
                            added_hits=len(ids.intersection(delta["added"])),
                            displaced_hits=len(ids.intersection(delta["displaced"])))
            if judge is not None:
                verdict = "no_delivery"
                if p and p["status"] in ("hypothesis", "abstain"):
                    value = p["private_answer"] if p["status"] == "hypothesis" else "ABSTAIN"
                    pair = (p["status"], value)
                    if pair not in cache:
                        try:
                            yes, status = judge((g["question_type"], g["question"], g["answer"],
                                                 value, refusal, None), "official")
                        except ValueError as exc:
                            if str(exc) not in ("calibration allowance exceeded", "reserved control token"):
                                raise
                            yes, status = None, "unresolved"
                        cache[pair] = ("yes" if yes else "no") if status == "valid" and type(yes) is bool else "unresolved"
                    verdict = cache[pair]
                diag["verdict"] = verdict
            out["arms"][name] = diag
        rows.append(out)
    return rows


def summarize(rows, semantic, *, relational=False, names=None):
    names = tuple(names) if names is not None else (k.RELATED_ARMS if relational else ARMS)
    summary = dict(n=len(rows), answerable=sum(not r["abstain"] for r in rows),
                   formal_gate=False, qa_accuracy=None, actual_cost=None, arms={}, paired={})
    for name in names:
        counts = Counter()
        for r in rows:
            a = r["arms"][name]
            counts.update({f:a[f] for f in (*matched.METERS, "ranked_hits", "packed_hits", "cited_hits")})
            if relational and name == "relational":
                counts.update({f:a[f] for f in ("added", "displaced", "added_hits", "displaced_hits")})
            for f in ("ranked", "packed", "cited"):
                counts[f + "_complete"] += int(bool(r["required"]) and a[f + "_hits"] == r["required"])
            counts["packet_" + a["packet_status"]] += 1
            counts["proposal_" + a["proposal_status"]] += 1
            counts["hypothesis_on_refusal"] += int(r["abstain"] and a["proposal_status"] == "hypothesis")
            counts["abstain_on_answerable"] += int(not r["abstain"] and a["proposal_status"] == "abstain")
            if semantic:
                counts["verdict_" + a["verdict"]] += 1
                counts["yes_and_all_cited"] += int(a["verdict"] == "yes" and bool(r["required"])
                                                  and a["cited_hits"] == r["required"])
        stats = dict(counts=dict(counts))
        arms = [r["arms"][name] for r in rows]
        for field in ("retrieval_ms", "pack_ms", "reader_ms", "path_ms"):
            times = sorted(sum(a[f] for f in ("retrieval_ms", "pack_ms", "reader_ms"))
                           if field == "path_ms" else a[field] for a in arms)
            for q in (50, 95):
                stats[f"{field}_p{q}"] = times[math.ceil(q / 100 * len(times)) - 1]
        if semantic:
            yes = counts["verdict_yes"]
            stats["tokens_per_yes"] = (counts["input"] + counts["output"]) / yes if yes else None
        summary["arms"][name] = stats
    if semantic:
        for name in names[1:]:
            for subset, selected in (("all", rows), ("answerable", [r for r in rows if not r["abstain"]])):
                summary["paired"][name + "_minus_" + names[0] + "/" + subset] = scoring.compare(
                    [r["arms"][name]["verdict"] for r in selected],
                    [r["arms"][names[0]]["verdict"] for r in selected])
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    p = sub.add_parser("collect")
    for field in ("prepared", "weights", "e5_dir", "prediction"):
        p.add_argument(field, type=Path)
    p.add_argument("--limit", type=int, choices=k.BUDGETS, required=True)
    p.add_argument("--max-e5-calls", type=int, required=True)
    p.add_argument("--max-e5-input", type=int, required=True)
    p = sub.add_parser("collect-relational")
    for field in ("prepared", "weights", "prediction"):
        p.add_argument(field, type=Path)
    p.add_argument("--limit", type=int, choices=k.BUDGETS, required=True)
    p = sub.add_parser("score")
    p.add_argument("--relational", action="store_true")
    for field in ("prepared", "weights", "prediction", "data"):
        p.add_argument(field, type=Path)
    p.add_argument("digest")
    p.add_argument("--upstream", type=Path)
    p.add_argument("--judge-weights", type=Path)
    p.add_argument("--receipt", type=Path)
    p = sub.add_parser("judge")
    p.add_argument("--relational", action="store_true")
    for field in ("prediction", "data", "receipt"):
        p.add_argument(field, type=Path)
    p.add_argument("digest")
    p.add_argument("receipt_digest")
    p.add_argument("--upstream", type=Path, required=True)
    p.add_argument("--judge-weights", type=Path, required=True)
    args = parser.parse_args()
    if args.mode == "collect":
        print("RETRIEVAL_PREDICTIONS", *collect_file(
            args.prepared, args.weights, args.e5_dir, args.prediction, limit=args.limit,
            max_e5_calls=args.max_e5_calls, max_e5_input=args.max_e5_input), flush=True)
        return
    if args.mode == "collect-relational":
        print("RELATIONAL_PREDICTIONS", *collect_relational_file(
            args.prepared, args.weights, args.prediction, limit=args.limit), flush=True)
        return
    tag = "RELATIONAL" if args.relational else "RETRIEVAL"
    need((args.upstream is None) == (args.judge_weights is None))
    seal = original._sealed(args.prediction, args.digest)
    data = original._sealed(args.data, original.DATASET_SHA256)
    if args.mode == "judge":
        receipt = original._sealed(args.receipt, args.receipt_digest)
        truth, required = verify_receipt(seal, args.digest, receipt, private.cohort(), data,
                                         relational=args.relational)
    else:
        queries, corpus = qa.dev_inputs(args.prepared)
        count, predict, physical = qa.load_model(args.weights / qa.MODEL,
                                                 max_calls=100 if args.relational else 150)
        truth, required = verify(seal, queries, corpus, count, private.cohort(), data,
                                 relational=args.relational)
        need(not physical)
        del count, predict
        if args.receipt is not None:
            need(args.upstream is None)
            print(tag + "_VERIFICATION", private.write_private(
                args.receipt, verification_receipt(seal, args.digest,
                                                   relational=args.relational)), flush=True)
    judge = scoring.pinned_judge(args.upstream, args.judge_weights) if args.upstream is not None else None
    rows = evaluate(seal, truth, required, judge, relational=args.relational)
    result = summarize(rows, judge is not None, relational=args.relational)
    result.update(prediction_sha=args.digest, dataset=original.DATASET_SHA256,
                  reader_usage=seal["usage"],
                  judge_usage=judge.ledger() if judge else None,
                  latency_scope="logical_standalone_path_not_end_to_end_wall_clock")
    if not args.relational:
        result["e5"] = seal["e5"]
    for row in rows:
        print(tag + ("_VERDICT" if judge else "_COVERAGE"), json.dumps(row, allow_nan=False), flush=True)
    print(tag + ("_RESULT" if judge else "_CONTROL"), json.dumps(result, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
