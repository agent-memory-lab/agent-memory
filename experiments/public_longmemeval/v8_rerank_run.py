"""R12-O paired RRF/Cross-Encoder QA; experimental, no production authority.

Only two arms generate. Freeze exact original-source packets before reading;
identical actual prompts share one physical call, but logical usage remains
separate. Labels and judge are accessed only after blind prediction sealing.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
from time import perf_counter

from . import v8_active_qa as qa
from . import v8_active_score as original
from . import v8_matched_qa as matched
from . import v8_matched_score as scoring
from . import v8_reader_diagnostic as probe
from . import v8_reader_oracle_qa as private
from . import v8_retrieval_e5 as e5
from . import v8_retrieval_qa as k
from . import v8_retrieval_rerank as ce
from . import v8_retrieval_run as common

ARMS = ("rrf", "reranked")
LIMIT = 1024
CALLS = 100
need = matched.require


def meter(values):
    return {f: values.get(f, 0) for f in matched.METERS}


def pins():
    p = k.cohort_pins(LIMIT, True)
    return dict(p, schema="v8-rerank-paired/1", arms=list(ARMS), call_limit=CALLS)


def run_case(query, record, count, predict, physical, semantic, rerank, *, reverse=False):
    plans, requests = k.plan_case(query, record, count, semantic, rerank=rerank, limit=LIMIT)
    audit = {n: plans[n]["ranked"] for n in ("bm25", "e5")}
    arms = {n: plans[n] for n in ARMS}
    unique = {requests[n][0] for n in ARMS if n in requests}
    before_case = meter(physical)
    need(before_case["calls"] + len(unique) <= CALLS)
    cache, logical = {}, Counter()
    for name in reversed(ARMS) if reverse else ARMS:
        a = arms[name]
        a["proposal"] = None
        if name not in requests:
            continue
        prompt, expected = requests[name]
        if prompt not in cache:
            before = meter(physical)
            start = perf_counter()
            raw, inp, out = predict(prompt)
            elapsed = 1000 * (perf_counter() - start)
            need(type(raw) is str and type(inp) is int and inp == expected
                 and type(out) is int and 0 <= out <= qa.OUTPUT
                 and {f: physical.get(f, 0) - before[f] for f in matched.METERS}
                 == dict(calls=1, input=inp, output=out))
            cache[prompt] = dict(probe.proposal(raw, a["packet"]),
                                 calls=1, input=inp, output=out, ms=elapsed,
                                 prompt_sha256=probe.digest(prompt), response_sha256=probe.digest(raw))
        a["proposal"] = dict(cache[prompt])
        matched.answer_fields(a["proposal"], set(a["packet"]), proposal=True)
        logical.update(meter(a["proposal"]))
    return dict(case_id=query["case_id"], rank_inputs=audit, arms=arms,
                usage=meter(logical),
                physical_usage={f: physical.get(f, 0) - before_case[f] for f in matched.METERS})


def validate(seal, queries, corpus, count, keys):
    """Independently replay visible scope, deterministic RRF and actual packing.

    E5 and BGE scores are not regenerated; frozen order and pinned execution
    receipts are checked, not asserted to prove semantic relevance.
    """
    need(all(seal.get(f) == v for f, v in pins().items()))
    rows = seal["rows"]
    need(len(keys) == len(rows) == 50 and set(queries) == set(corpus) == keys
         and [r["case_id"] for r in rows] == sorted(keys))
    logical_total, physical_total = Counter(), Counter()
    for row in rows:
        key = row["case_id"]
        audit, arms = row["rank_inputs"], row["arms"]
        need(set(audit) == {"bm25", "e5"} and set(arms) == set(ARMS))
        plans, requests = k.plan_case(
            queries[key], corpus[key], count, lambda *args: audit["e5"],
            rerank=lambda *args: arms["reranked"]["ranked"], limit=LIMIT)
        need(audit["bm25"] == plans["bm25"]["ranked"])
        logical, physical, cache = Counter(), Counter(), {}
        for name in ARMS:
            a = arms[name]
            need(all(a[f] == plans[name][f] for f in
                     ("ranked", "packet", "packet_status", "prompt_tokens"))
                 and matched.number(a["retrieval_ms"]) and matched.number(a["pack_ms"]))
            p = a["proposal"]
            if name not in requests:
                need(p is None)
                continue
            prompt, inp = requests[name]
            need(p is not None and type(p["calls"]) is int and p["calls"] == 1
                 and type(p["input"]) is int and p["input"] == inp <= LIMIT
                 and type(p["output"]) is int and 0 <= p["output"] <= qa.OUTPUT
                 and p["prompt_sha256"] == probe.digest(prompt)
                 and type(p["response_sha256"]) is str
                 and re.fullmatch(r"[a-f0-9]{64}", p["response_sha256"]) is not None
                 and matched.number(p["ms"]))
            matched.answer_fields(p, set(a["packet"]), proposal=True)
            logical.update(meter(p))
            if prompt in cache:
                need(p == cache[prompt])
            else:
                physical.update(meter(p))
                cache[prompt] = p
        need(row["usage"] == meter(logical) and row["physical_usage"] == meter(physical))
        logical_total.update(logical)
        physical_total.update(physical)
    need(seal["usage"] == meter(logical_total)
         and seal["physical_usage"] == meter(physical_total)
         and physical_total["calls"] <= logical_total["calls"] <= CALLS)
    return rows


def validate_resources(seal):
    common.validate_e5(dict(e5=seal["e5"], rows=[
        dict(arms=dict(e5=dict(ranked=r["rank_inputs"]["e5"]))) for r in seal["rows"]]))
    p = seal["reranker"]
    need(p["model_sha"] == ce.MODEL_SHA256 and p["tokenizer_sha"] == ce.TOKENIZER_SHA256)
    need(type(p["max_calls"]) is int and p["max_calls"] > 0
         and type(p["max_input"]) is int and p["max_input"] > 0)
    u = p["usage"]
    need(all(type(v) is int and v >= 0 for v in u.values()))
    expected = [r["arms"]["rrf"]["ranked"] for r in seal["rows"]]
    need(u.get("completed_cases", 0) == sum(bool(r) for r in expected)
         and u.get("source_rows", 0) == sum(map(len, expected))
         and u.get("source_rows", 0) <= u.get("windows", 0)
         and u.get("calls", 0) <= u.get("windows", 0) <= ce.BATCH * u.get("calls", 0)
         and u.get("windows", 0) <= u.get("input", 0) <= ce.MAX_PAIR * u.get("windows", 0)
         and u.get("input", 0) <= u.get("padded_input", 0) <= ce.MAX_PAIR * u.get("windows", 0))
    for f in ("calls", "input", "padded_input"):
        need(u.get("attempted_" + f, 0) == u.get(f, 0))
    need(u.get("calls", 0) <= p["max_calls"] and u.get("padded_input", 0) <= p["max_input"])


def collect_file(prepared, weights, e5_dir, ce_dir, output, *, max_e5_calls, max_e5_input,
                 max_ce_calls, max_ce_input):
    from agent_memory_local_models.e5 import MODEL_REVISION, MODEL_SHA256, TOKENIZER_SHA256
    queries, corpus = qa.dev_inputs(prepared)
    keys = private.cohort()
    need(set(queries) == set(corpus) == keys)
    ep = dict(revision=MODEL_REVISION, weight_sha=MODEL_SHA256, tokenizer_sha=TOKENIZER_SHA256,
              max_calls=max_e5_calls, max_input=max_e5_input)
    cp = dict(model_sha=ce.MODEL_SHA256, tokenizer_sha=ce.TOKENIZER_SHA256,
              max_calls=max_ce_calls, max_input=max_ce_input)
    output = matched.reserve_output(output, pins=dict(pins(), e5=ep, reranker=cp))
    rank = e5.E5Ranker.pinned(e5_dir, max_calls=max_e5_calls, max_input=max_e5_input)
    rerank = ce.CrossEncoderRanker.pinned(ce_dir, max_calls=max_ce_calls, max_input=max_ce_input)
    count, predict, physical = qa.load_model(weights / qa.MODEL, max_calls=CALLS)
    rows, logical = [], Counter()
    for i, key in enumerate(sorted(keys)):
        row = run_case(queries[key], corpus[key], count, predict, physical, rank, rerank,
                       reverse=bool(i % 2))
        rows.append(row)
        logical.update(row["usage"])
        print("RERANK_FROZEN_CASE", i + 1, meter(physical), dict(rank.usage),
              dict(rerank.usage), flush=True)
    seal = dict(pins(), rows=rows, usage=meter(logical), physical_usage=meter(physical),
                e5=dict(ep, usage=dict(rank.usage)), reranker=dict(cp, usage=dict(rerank.usage)))
    validate(seal, queries, corpus, count, keys)
    validate_resources(seal)
    return private.write_private(output, seal)


def receipt(seal, digest):
    need(type(digest) is str and re.fullmatch(r"[a-f0-9]{64}", digest) is not None
         and all(seal.get(f) == v for f, v in pins().items()))
    return dict(schema="v8-rerank-verified/1", prediction_sha=digest, pins=pins(),
                cohort=[r["case_id"] for r in seal["rows"]])


def annotate_diagnostics(seal, rows, semantic):
    """Emit commitments and strict state separately from raw judge verdicts."""
    need(len(seal["rows"]) == len(rows))
    for frozen, row in zip(seal["rows"], rows, strict=True):
        need(frozen["case_id"] == row["case_id"] and set(row["arms"]) == set(ARMS))
        row["physical_usage"] = frozen["physical_usage"]
        row["logical_usage"] = frozen["usage"]
        proposals = [frozen["arms"][n]["proposal"] for n in ARMS]
        row["shared_reader"] = bool(proposals[0] and proposals[1]
                                    and proposals[0]["prompt_sha256"] == proposals[1]["prompt_sha256"])
        for n, p in zip(ARMS, proposals, strict=True):
            a = row["arms"][n]
            a["prompt_sha256"] = p["prompt_sha256"] if p else None
            a["response_sha256"] = p["response_sha256"] if p else None
            if semantic:
                expected = "abstain" if row["abstain"] else "hypothesis"
                a["strict_verdict"] = (a["verdict"] if a["proposal_status"] == expected
                                        else "no_delivery" if a["verdict"] == "no_delivery" else "no")
                a["strict"] = int(a["strict_verdict"] == "yes")
    if not semantic:
        return None
    result = dict(arms={}, paired={}, shared_reader=sum(r["shared_reader"] for r in rows))
    for n in ARMS:
        a = [r["arms"][n] for r in rows]
        yes = sum(x["strict"] for x in a)
        result["arms"][n] = dict(strict=yes,
            correct_answer=sum(r["arms"][n]["strict"] for r in rows if not r["abstain"]),
            correct_refusal=sum(r["arms"][n]["strict"] for r in rows if r["abstain"]),
            unresolved=sum(x["strict_verdict"] == "unresolved" for x in a),
            tokens_per_strict=(sum(x["input"] + x["output"] for x in a) / yes if yes else None))
    for label, subset in (("all", rows), ("answerable", [r for r in rows if not r["abstain"]]),
                          ("refusal", [r for r in rows if r["abstain"]])):
        if subset:
            result["paired"]["reranked_minus_rrf/" + label] = scoring.compare(
                [r["arms"]["reranked"]["strict_verdict"] for r in subset],
                [r["arms"]["rrf"]["strict_verdict"] for r in subset])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    p = sub.add_parser("collect")
    for f in ("prepared", "weights", "e5_dir", "ce_dir", "prediction"):
        p.add_argument(f, type=Path)
    for f in ("e5-calls", "e5-input", "ce-calls", "ce-input"):
        p.add_argument("--max-" + f, type=int, required=True)
    p = sub.add_parser("score")
    for f in ("prepared", "weights", "prediction", "data", "receipt"):
        p.add_argument(f, type=Path)
    p.add_argument("digest")
    p = sub.add_parser("judge")
    for f in ("prediction", "data", "receipt"):
        p.add_argument(f, type=Path)
    p.add_argument("digest")
    p.add_argument("receipt_digest")
    p.add_argument("--upstream", type=Path, required=True)
    p.add_argument("--judge-weights", type=Path, required=True)
    args = parser.parse_args()
    if args.mode == "collect":
        print("RERANK_PREDICTIONS", collect_file(
            args.prepared, args.weights, args.e5_dir, args.ce_dir, args.prediction,
            max_e5_calls=args.max_e5_calls, max_e5_input=args.max_e5_input,
            max_ce_calls=args.max_ce_calls, max_ce_input=args.max_ce_input), flush=True)
        return
    seal = original._sealed(args.prediction, args.digest)
    keys = private.cohort()
    validate_resources(seal)
    if args.mode == "score":
        queries, corpus = qa.dev_inputs(args.prepared)
        count, predict, physical = qa.load_model(args.weights / qa.MODEL, max_calls=CALLS)
        validate(seal, queries, corpus, count, keys)
        need(not any(meter(physical).values()))
        del count, predict
    else:
        verified = original._sealed(args.receipt, args.receipt_digest)
        need(verified == receipt(seal, args.digest) and verified["cohort"] == sorted(keys))
    data = original._sealed(args.data, original.DATASET_SHA256)
    truth, required = common.truth_and_coverage(seal, keys, data)
    if args.mode == "score":
        print("RERANK_VERIFICATION", private.write_private(args.receipt, receipt(seal, args.digest)), flush=True)
    judge = scoring.pinned_judge(args.upstream, args.judge_weights) if args.mode == "judge" else None
    rows = common.evaluate(seal, truth, required, judge, names=ARMS)
    strict = annotate_diagnostics(seal, rows, judge is not None)
    result = common.summarize(rows, judge is not None, names=ARMS)
    result["strict_diagnostic"] = strict
    result.update(prediction_sha=args.digest, reader_usage=seal["physical_usage"],
                  logical_reader_usage=seal["usage"], e5=seal["e5"], reranker=seal["reranker"],
                  judge_usage=judge.ledger() if judge else None,
                  latency_scope="logical_standalone_path_not_end_to_end_wall_clock")
    for row in rows:
        print("RERANK_VERDICT" if judge else "RERANK_COVERAGE", json.dumps(row, allow_nan=False), flush=True)
    print("RERANK_RESULT" if judge else "RERANK_CONTROL", json.dumps(result, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
