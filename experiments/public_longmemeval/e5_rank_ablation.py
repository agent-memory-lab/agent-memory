"""Frozen dev-only E5 rank-fusion ablation; no paid endpoint or holdout tuning.

The RRF and E5 arms run the same guarded native kernel, on independent case
DBs, with identical candidate-span recording and evidence budgets. Ranking
may affect the existing source-context expansion; no production defaults change.
The labelled-turn evaluator is separate and never used by the retriever.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import platform
import re
import subprocess
import tempfile
from time import perf_counter

from . import development_retrieval as dev
from .e5_cpu import E5CPU, RankOnlyE5Reranker, MODEL_ID, MODEL_REVISION, MODEL_SHA256

PROTOCOL = "longmemeval-s-cleaned/development-e5-rank-only/1"
ARMS = (*dev.ARMS, "native-e5-rank-only")
STATS = ("embedding_requests", "inputs", "split_inputs", "segments", "body_tokens",
         "model_calls", "model_tokens", "padded_tokens", "encoder_seconds")


def stats_delta(before, after):
    out = {key: after.get(key, 0) - before.get(key, 0) for key in STATS}
    validate_stats(out)
    return out


def validate_stats(value):
    if set(value) != set(STATS) or any(type(value[k]) is not int or value[k] < 0
                                      for k in STATS if k != "encoder_seconds"):
        raise ValueError("invalid model counter")
    elapsed = value["encoder_seconds"]
    if type(elapsed) not in (int, float) or not isfinite(elapsed) or elapsed < 0:
        raise ValueError("invalid encoder timing")
    requests, inputs, split, segments, body, calls, tokens, padded = (value[k] for k in STATS[:-1])
    if not (requests <= calls <= segments <= 8*calls and
            split <= inputs <= segments <= body <= tokens <= padded <= 512*segments):
        raise ValueError("inconsistent model accounting")
    if bool(calls) != bool(requests) or bool(calls) != bool(inputs) or (not calls and elapsed):
        raise ValueError("empty model accounting mismatch")


def check_manifest(manifest):
    expected = {"model_id": MODEL_ID, "revision": MODEL_REVISION, "model_sha256": MODEL_SHA256,
                "dimensions": 384, "max_tokens": 512, "batch_size": 8, "threads": 2,
                "provider": "CPUExecutionProvider",
                "aggregation": "attention-mask-mean-l2/token-weighted-segments/1"}
    if any(manifest.get(k) != v for k,v in expected.items()):
        raise ValueError("unexpected model manifest")
    if not re.fullmatch(r"[0-9a-f]{64}", manifest.get("tokenizer_sha256", "")):
        raise ValueError("missing tokenizer fingerprint")
    if any(not isinstance(manifest.get(k), str) or not manifest[k] for k in ("runtime", "numpy", "tokenizers")):
        raise ValueError("missing dependency version")


def canonical(spans):
    return {key: tuple(sorted(tuple(pair) for pair in values)) for key, values in spans.items()}


async def native(question, windows, db, provider=None):
    from .candidate_attribution import RecordingReranker
    from .reader_context import core_reader_context
    from agent_memory.composition import build_local_kernel
    from agent_memory.domain import MemoryEvent, MemoryQuery, MemoryScope
    from agent_memory.retrieval.packing import token_estimate

    scope = MemoryScope("public-development-retrieval", session_id="one-case")
    recorder = RecordingReranker(windows)
    before = dict(provider.stats) if provider else {}
    if provider is not None:
        recorder.delegate = RankOnlyE5Reranker(provider)
    kernel = build_local_kernel(db, reranker=recorder, require_delivery_guard=True)
    started = perf_counter()
    try:
        await kernel.initialize()
        for wid, row in windows.items():
            saved = await kernel.ingest_event(MemoryEvent(scope=scope, event_type="agent.memory",
                content=row["text"], id=wid, idempotency_key=wid,
                occurred_at=datetime.fromisoformat(row["occurred_at"])))
            if saved.event_id != wid or saved.duplicate or saved.claim_ids:
                raise ValueError("unexpected ingestion")
        ingest = perf_counter() - started
        started = perf_counter()
        bundle = await kernel.retrieve(MemoryQuery(scope, question, limit=dev.ITEM_LIMIT,
            token_budget=dev.TOKEN_BUDGET, include_current_state=False))
        context = core_reader_context(bundle, {wid: wid for wid in windows},
                    token_budget=dev.TOKEN_BUDGET, item_limit=dev.ITEM_LIMIT)
        delivery = dev.evidence_result(context.delivered, windows, token_estimate)
        trace = bundle.retrieval_metadata["retrieval_stages"]
        candidate, ranked = recorder.selected(trace)
        if canonical(candidate) != canonical(ranked):
            raise ValueError("ranker changed exact candidate membership")
        elapsed = perf_counter() - started
        stats = stats_delta(before, dict(provider.stats) if provider else {})
        if provider is not None and sum(map(len, candidate.values())) >= 2 and not stats["model_calls"]:
            raise ValueError("semantic arm did not run model")
        return {**delivery, "candidate_spans": candidate, "rerank_rounds": len(recorder.rounds),
                "ingest_seconds": ingest, "retrieval_seconds": elapsed, "model_stats": stats}
    finally:
        await kernel.close()


async def smoke(provider):
    """Real ONNX/tokenizer smoke, separate from scored-case counters."""
    before = dict(provider.stats)
    started = perf_counter()
    v = await provider.embed_for_retrieval("which animal purrs?", (
        "a cat purrs", "a diesel locomotive moves freight", "cat " * 1100))
    np = provider._np
    a = np.asarray(v)
    if a.shape != (4, 384) or not np.isfinite(a).all() or not np.allclose(np.linalg.norm(a, axis=1), 1):
        raise ValueError("real model output shape or normalization mismatch")
    if float(a[0] @ a[1]) <= float(a[0] @ a[2]):
        raise ValueError("real model semantic smoke ordering failed")
    s = stats_delta(before, dict(provider.stats))
    if s["split_inputs"] != 1 or s["inputs"] != 4 or s["segments"] < 5:
        raise ValueError("long-passage smoke did not exercise segmentation")
    return {"stats": s, "seconds": perf_counter()-started,
            "positive_cosine": float(a[0] @ a[1]), "negative_cosine": float(a[0] @ a[2])}


def identity(prepared, *, scoring=False):
    from .core import core_identity
    from .public_retrieval import DATASET_REVISION, DATASET_SHA256, sha
    selected, manifest = dev.pinned_inputs(prepared, score=scoring)
    core = core_identity()
    if not core["git_revision"] or subprocess.check_output([
        "git", "diff", "--name-only", "HEAD", "--", "src", "experiments/public_longmemeval"], text=True).strip():
        raise ValueError("clean source checkout required")
    return selected, {"protocol": PROTOCOL, "split": "development", "cases": len(selected),
        "window_mode": "turn-aligned", "dataset_revision": DATASET_REVISION, "dataset_sha256": DATASET_SHA256,
        "prepared_manifest_sha256": manifest, "core_identity": core, "runner_sha256": sha(Path(__file__)),
        "estimated_content_token_cap": dev.TOKEN_BUDGET, "item_limit": dev.ITEM_LIMIT,
        "window_token_cap": dev.CHUNK_BUDGET, "arms": list(ARMS), "rank_weights": [0.35,0.65],
        "model_api_cost_usd": 0, "paid_api_calls": 0}


async def retrieve(prepared, model_dir, output):
    selected, manifest = identity(prepared)
    if output.exists():
        raise FileExistsError(output)
    queries = dev.read_selected(prepared / "queries.jsonl", selected)
    corpus = dev.read_selected(prepared / "corpus.jsonl", selected)
    started = perf_counter()
    provider = E5CPU(model_dir)
    load = perf_counter() - started
    check_manifest(provider.manifest)
    smoke_report = await smoke(provider)
    before = dict(provider.stats)
    rows = []
    with tempfile.TemporaryDirectory(prefix="public-e5-rank-") as tmp:
        for i, cid in enumerate(sorted(selected)):
            q = queries[cid]
            if set(q) != {"case_id", "question", "question_date"}:
                raise ValueError("unexpected query fields")
            windows = dev.make_windows(corpus.pop(cid), window_mode="turn-aligned")
            baseline = dev.bm25_arm(q["question"], windows)
            baseline["model_stats"] = stats_delta({}, {})
            # Alternate order of native controls to reduce fixed-order CPU timing bias.
            variants = [(ARMS[1],None),(ARMS[2],provider)]
            if i % 2:
                variants.reverse()
            case_rows = {ARMS[0]: baseline}
            for arm, model in variants:
                case_rows[arm] = await native(q["question"], windows, Path(tmp)/f"{i}-{arm}.sqlite3", model)
            if canonical(case_rows[ARMS[1]]["candidate_spans"]) != canonical(case_rows[ARMS[2]]["candidate_spans"]):
                raise ValueError("RRF and E5 selected candidate pools differ")
            rows.extend({"case_id": cid, "arm": arm, **case_rows[arm]} for arm in ARMS)
            print(json.dumps({"completed_cases": i+1, "model_calls": provider.stats["model_calls"]}), flush=True)
    stats = stats_delta(before, dict(provider.stats))
    dev.write_new(output, {**manifest, "model": provider.manifest, "model_init_seconds": load,
        "smoke": smoke_report, "model_stats": stats, "model_calls": stats["model_calls"],
        "model_tokens": stats["model_tokens"], "python": platform.python_version(),
        "platform": platform.platform(), "rows": rows})


def validate_rows(run, selected):
    rows = {(r["case_id"], r["arm"]):r for r in run["rows"]}
    if len(rows) != len(run["rows"]) or set(rows) != {(cid, arm) for cid in selected for arm in ARMS}:
        raise ValueError("incomplete or duplicate comparison")
    check_manifest(run["model"])
    validate_stats(run["model_stats"])
    validate_stats(run["smoke"]["stats"])
    total = Counter()
    for (cid, arm), row in rows.items():
        stats = row["model_stats"]
        validate_stats(stats)
        if arm != ARMS[2] and any(stats.values()):
            raise ValueError("model accounting in zero-model control")
        total.update(stats)
        if arm == ARMS[2] and canonical(row["candidate_spans"]) != canonical(rows[(cid, ARMS[1])]["candidate_spans"]):
            raise ValueError("candidate membership mismatch")
    if (any(total[k] != run["model_stats"][k] for k in STATS[:-1]) or
        abs(total["encoder_seconds"]-run["model_stats"]["encoder_seconds"]) > 1e-6 or
        run["model_calls"] != total["model_calls"] or run["model_tokens"] != total["model_tokens"] or
        not total["model_calls"]):
        raise ValueError("aggregate model accounting mismatch")
    return rows


def score_case(row, target, windows, labels):
    from .answer_turn_coverage import turn_coverage
    from .public_retrieval import metrics
    from agent_memory.retrieval.packing import token_estimate
    # Independently rebuild exact delivered source text and recompute budget.
    used = sum(token_estimate(windows[wid]["text"][lo:hi]) for wid, spans in row["window_spans"].items() for lo,hi in spans)
    if used != row["estimated_content_tokens"] or used > dev.TOKEN_BUDGET:
        raise ValueError("delivery token mismatch")
    coverage = turn_coverage(row, windows, labels)
    ranking = row["ranking"]
    if (len(ranking) != len(set(ranking)) or len(ranking) > row["delivered_items"] or
        set(ranking) != {sid for sid,n in row["delivered_window_chars"].items() if n}):
        raise ValueError("invalid delivered ranking")
    for name in ("retrieval_seconds", "ingest_seconds"):
        v = row[name]
        if type(v) not in (int,float) or not isfinite(v) or v < 0:
            raise ValueError("invalid latency")
    if target["abstention"] or not labels:
        return None
    relevant = set(target["answer_source_ids"])
    if not relevant or not relevant <= set(row["session_window_chars"]):
        raise ValueError("invalid gold sessions")
    return {**coverage, **{k:v for n in (5,10) for k,v in metrics(ranking,relevant,n).items()},
            **{f"session_recall@{n}":len(relevant.intersection(ranking[:n]))/len(relevant) for n in (5,10)}}


def quality_gate(arms):
    """Predeclared quality gate; latency and governance still require review."""
    baseline, candidate, bm25 = arms[ARMS[1]], arms[ARMS[2]], arms[ARMS[0]]
    full = "labelled_turn_full_fraction"
    all_full = "all_labelled_turns_full"
    recall = "session_recall@10"
    checks = {
        "full_turn_gain_at_least_3pp": candidate[full] - baseline[full] >= .03 - 1e-12,
        "session_recall_nonregression": candidate[recall] >= baseline[recall] - 1e-12,
        "all_full_nonregression": candidate[all_full] >= baseline[all_full] - 1e-12,
        "full_turn_above_bm25": candidate[full] > bm25[full] + 1e-12,
    }
    return {"checks": checks, "passed": all(checks.values()),
            "full_turn_delta_pp":100*(candidate[full]-baseline[full]),
            "session_recall_delta_pp":100*(candidate[recall]-baseline[recall]),
            "all_full_delta_pp":100*(candidate[all_full]-baseline[all_full]),
            "query_p95_ratio": candidate["query_p95_s"]/baseline["query_p95_s"]
                if baseline["query_p95_s"] > 0 else None}


def score(prepared, results, data, output):
    from .answer_turn_coverage import labelled_turn_ranges
    from .public_retrieval import DATASET_SHA256, sha, stable, timestamp
    selected, expected = identity(prepared, scoring=True)
    run = json.loads(results.read_text(encoding="utf-8"))
    if any(run.get(k)!=v for k,v in expected.items()) or sha(data)!=DATASET_SHA256:
        raise ValueError("run identity mismatch")
    rows = validate_rows(run, selected)
    gold = dev.read_selected(prepared / "gold.evaluator-only.jsonl", selected)
    cases = {}
    for raw in json.loads(data.read_text(encoding="utf-8")):
        cid = "case-"+stable(raw["question_id"])[:24]
        if cid in selected:
            if cid in cases:
                raise ValueError("duplicate raw case")
            cases[cid] = raw
    if set(cases)!=selected:
        raise ValueError("incomplete evaluator cohort")
    per_case, excluded = [], Counter()
    by_arm, by_type = defaultdict(list), defaultdict(list)
    for cid in sorted(selected):
        raw, target = cases.pop(cid), gold[cid]
        if target["split"]!="development":
            raise ValueError("holdout not eligible")
        labels, unusable = labelled_turn_ranges(raw)
        sessions = [{"source_id": f"session-{i:04d}", "occurred_at": timestamp(date),
                    "turns":[{"role":t["role"],"content":t["content"]} for t in turns if t["role"] in {"user","assistant"}]}
                    for i,(date,turns) in enumerate(zip(raw["haystack_dates"],raw["haystack_sessions"],strict=True))]
        windows = dev.make_windows({"case_id":cid,"sessions":sessions},window_mode="turn-aligned")
        scored = {arm:score_case(rows[(cid,arm)],target,windows,labels) for arm in ARMS}
        if target["abstention"] or unusable or not labels:
            excluded["abstention" if target["abstention"] else "unusable" if unusable else "missing"] += 1
            continue
        for arm,val in scored.items():
            by_arm[arm].append(val)
            by_type[(arm,target["question_type"])].append(val)
        per_case.append({"case_id":cid,"question_type":target["question_type"],"arms":scored})
    def agg(vals):
        if not vals:
            raise ValueError("no scored cases")
        return {"scored_cases":len(vals),"labelled_turns":sum(v["labelled_turns"] for v in vals),
                **{k:sum(v[k] for v in vals)/len(vals) for k in vals[0] if k!="labelled_turns"}}
    arms = {}
    for arm in ARMS:
        rs = [rows[(cid,arm)] for cid in sorted(selected)]
        lat = [r["retrieval_seconds"] for r in rs]
        cold = [r["retrieval_seconds"]+r["ingest_seconds"] for r in rs]
        arms[arm] = {**agg(by_arm[arm]),"by_type":{t:agg(v) for (a,t),v in by_type.items() if a==arm},
                     "query_p50_s":dev.percentile(lat,.5),"query_p95_s":dev.percentile(lat,.95),
                     "ingest_plus_query_p50_s":dev.percentile(cold,.5),"ingest_plus_query_p95_s":dev.percentile(cold,.95),
                     "mean_estimated_content_tokens":sum(r["estimated_content_tokens"] for r in rs)/len(rs),
                     "model_stats":{k:sum(r["model_stats"][k] for r in rs) for k in STATS}}
    dev.write_new(output,{**{k:v for k,v in run.items() if k!="rows"},"rankings_sha256":sha(results),
                  "excluded":dict(excluded),"arms_report":arms,"per_case":per_case,
                  "quality_gate":quality_gate(arms),
                  "paired_case_deltas":[{"case_id":r["case_id"],"question_type":r["question_type"],
                       "delta":{k:r["arms"][ARMS[2]][k]-r["arms"][ARMS[1]][k]
                                for k in r["arms"][ARMS[1]] if k!="labelled_turns"}} for r in per_case],
                  "answer_accuracy":None,
                  "limitations":["Development only; no QA accuracy or independent Dense candidate retrieval.",
                  "Native arms include identical trace instrumentation; BM25 does not.",
                  "Ranking also affects existing downstream source-context expansion.",
                  "Local model runtime and load are reported; zero paid API cost is not zero compute cost.",
                  "Weights and token segment aggregation are fixed experimental choices."]})


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="command",required=True)
    for name in ("retrieve","score"):
        a=sub.add_parser(name)
        a.add_argument("--prepared",type=Path,required=True)
        a.add_argument("--output",type=Path,required=True)
        if name=="retrieve":
            a.add_argument("--model-dir",type=Path,required=True)
        else:
            a.add_argument("--results",type=Path,required=True)
            a.add_argument("--data",type=Path,required=True)
    a=p.parse_args()
    if a.command=="retrieve":
        asyncio.run(retrieve(a.prepared,a.model_dir,a.output))
    else:
        score(a.prepared,a.results,a.data,a.output)


if __name__=="__main__":
    main()
