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
    seal = k.collect(queries, corpus, count, predict, physical, rank, limit=limit)
    seal["e5"] = dict(semantic_pins, usage=dict(rank.usage))
    validate_e5(seal)
    return private.write_private(output, seal), seal["usage"], seal["e5"]["usage"]


def verify(seal, queries, corpus, count, keys, data):
    """Complete independent preflight before any judge invocation."""
    need(set(queries) == set(corpus) == keys and len(keys) == 50)
    rows = k.validate_seal(seal, queries, corpus, count,
                           limit=seal["input_limit"], with_rerank=False)
    validate_e5(seal)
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


def evaluate(seal, truth, required, judge=None):
    """Only call after verify. Report source coverage, not entailment."""
    rows = []
    for row in seal["rows"]:
        key, arms = row["case_id"], row["arms"]
        g, ids = truth[key], required[key]
        refusal = "_abs" in g["question_id"]
        out = dict(case_id=key, category=g["question_type"], abstain=refusal,
                   required=len(ids), arms={})
        cache = {}
        for name in ARMS:
            a = arms[name]
            p = a["proposal"]
            cited = set(p["cited"]) if p else set()
            diag = dict(packet_status=a["packet_status"], proposal_status=p["status"] if p else "absent",
                        ranked_hits=len(ids.intersection(a["ranked"])),
                        packed_hits=len(ids.intersection(a["packet"])), cited_hits=len(ids & cited),
                        retrieval_ms=a["retrieval_ms"], pack_ms=a["pack_ms"],
                        reader_ms=p["ms"] if p else 0,
                        **{m:p[m] if p else 0 for m in matched.METERS})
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


def summarize(rows, semantic):
    summary = dict(n=len(rows), answerable=sum(not r["abstain"] for r in rows),
                   formal_gate=False, qa_accuracy=None, actual_cost=None, arms={}, paired={})
    for name in ARMS:
        counts = Counter()
        for r in rows:
            a = r["arms"][name]
            counts.update({f:a[f] for f in (*matched.METERS, "ranked_hits", "packed_hits", "cited_hits")})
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
        for name in ARMS[1:]:
            for subset, selected in (("all", rows), ("answerable", [r for r in rows if not r["abstain"]])):
                summary["paired"][name + "_minus_bm25/" + subset] = scoring.compare(
                    [r["arms"][name]["verdict"] for r in selected],
                    [r["arms"]["bm25"]["verdict"] for r in selected])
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
    p = sub.add_parser("score")
    for field in ("prepared", "weights", "prediction", "data"):
        p.add_argument(field, type=Path)
    p.add_argument("digest")
    p.add_argument("--upstream", type=Path)
    p.add_argument("--judge-weights", type=Path)
    args = parser.parse_args()
    if args.mode == "collect":
        print("RETRIEVAL_PREDICTIONS", *collect_file(
            args.prepared, args.weights, args.e5_dir, args.prediction, limit=args.limit,
            max_e5_calls=args.max_e5_calls, max_e5_input=args.max_e5_input), flush=True)
        return
    need((args.upstream is None) == (args.judge_weights is None))
    seal = original._sealed(args.prediction, args.digest)
    queries, corpus = qa.dev_inputs(args.prepared)
    count, predict, physical = qa.load_model(args.weights / qa.MODEL, max_calls=150)
    truth, required = verify(seal, queries, corpus, count, private.cohort(),
                             original._sealed(args.data, original.DATASET_SHA256))
    need(not physical)
    del count, predict
    judge = scoring.pinned_judge(args.upstream, args.judge_weights) if args.upstream is not None else None
    rows = evaluate(seal, truth, required, judge)
    result = summarize(rows, judge is not None)
    result.update(prediction_sha=args.digest, dataset=original.DATASET_SHA256,
                  reader_usage=seal["usage"], e5=seal["e5"],
                  judge_usage=judge.ledger() if judge else None,
                  latency_scope="logical_standalone_path_not_end_to_end_wall_clock")
    for row in rows:
        print("RETRIEVAL_VERDICT" if judge else "RETRIEVAL_COVERAGE", json.dumps(row, allow_nan=False), flush=True)
    print("RETRIEVAL_RESULT" if judge else "RETRIEVAL_CONTROL", json.dumps(result, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
