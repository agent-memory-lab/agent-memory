"""Development-only native candidate attribution; no production changes or models.

Capture the actual RRF inputs/outputs, reconcile with the final guarded trace,
then score original labelled turn coordinates in a separate process. Source
context and packing-input identity traces give only optimistic full-window
bounds, never an assertion of exact delivered text or authorization.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile
from time import perf_counter

from . import development_retrieval as dev

PROTOCOL = "longmemeval-s-cleaned/development-candidate-attribution/1"
RAW_PROTOCOL = "longmemeval-s-cleaned/development-candidate-attribution/2-raw"
STAGES = ("candidate_exact", "reranked_exact", "packing_input_upper_bound", "delivered_exact")


def protocol_for_mode(mode):
    if mode == "turn-aligned":
        return PROTOCOL
    if mode == "raw":
        return RAW_PROTOCOL
    raise ValueError("unknown attribution window mode")


def window_mode_for_run(run):
    mode = run.get("window_mode")
    if run.get("protocol") != protocol_for_mode(mode):
        raise ValueError("attribution window mode/protocol mismatch")
    return mode


def exact_spans(items, windows):
    """Record only verified body coordinates; no text, scores or gold labels."""
    from agent_memory.domain import MemoryKind
    from agent_memory.retrieval.evidence import SourceEvidence, complete_source_metadata_matches
    from agent_memory.retrieval.candidate_identity import source_ids

    result = defaultdict(list)
    for item in items:
        if item.kind != MemoryKind.EVENT or source_ids(item) != (item.id,) or item.id not in windows:
            raise ValueError("unexpected non-raw candidate")
        body = windows[item.id]["text"]
        if item.metadata.get("source_span") is None:
            if item.text != body or not complete_source_metadata_matches(item):
                raise ValueError("unverified whole candidate")
            span = (0, len(body))
        else:
            evidence = SourceEvidence.from_item(item, require_revision=True)
            if evidence is None or not evidence.matches_source(item.text, body):
                raise ValueError("unverified candidate span")
            span = (evidence.span.start, evidence.span.end)
        result[item.id].append(span)
    return dict(result)


def guarded_trace_rows(trace):
    if trace.get("identity_guard") != "current_authorized_snapshot" or trace.get("truncated") is not False:
        raise ValueError("guarded complete identity trace required")
    rows = trace["items"]
    if trace["count"] != len(rows):
        # Only public immutable case DBs are eligible. Do not publish the recorder
        # if any identity was removed at the authoritative delivery boundary.
        raise ValueError("trace filtered or incomplete")
    return rows


class RecordingReranker:
    def __init__(self, windows):
        from agent_memory.providers import ReciprocalRankFusionReranker
        self.delegate = ReciprocalRankFusionReranker()
        self.windows = windows
        self.rounds = []

    async def rerank(self, query, candidates):
        from agent_memory.retrieval.candidate_selection import stage_summary
        candidates = tuple(candidates)
        ranked = tuple(await self.delegate.rerank(query, candidates))
        self.rounds.append((stage_summary(candidates), stage_summary(ranked),
                            exact_spans(candidates, self.windows), exact_spans(ranked, self.windows)))
        return ranked

    def selected(self, trace):
        c = guarded_trace_rows(trace["candidate_recall"])
        r = guarded_trace_rows(trace["reranked"])
        matches = [(cs, rs) for pre, post, cs, rs in self.rounds
                   if not pre["truncated"] and not post["truncated"]
                   and pre["items"] == c and post["items"] == r]
        if not matches or any(pair != matches[0] for pair in matches):
            raise ValueError("selected candidate round not uniquely attributable")
        return matches[0]


def upper_bound(trace, windows):
    rows = guarded_trace_rows(trace)
    result = {}
    for row in rows:
        if row["kind"] != "event" or row["id"] not in windows:
            raise ValueError("unknown packing input identity")
        result[row["id"]] = [(0, len(windows[row["id"]]["text"]))]
    return result


def original_turn_hits(spans, windows, labels):
    """Independent half-open interval projection excluding repeated date prefixes."""
    if not isinstance(spans, dict) or not set(spans).issubset(windows):
        raise ValueError("unknown source coordinate")
    by_session = defaultdict(list)
    for wid, pairs in spans.items():
        window = windows[wid]
        dev.merged_length(pairs, len(window["text"]))  # validates all coordinates
        prefix, offset = window["prefix_chars"], window["body_start"]
        by_session[window["session_id"]].extend(
            (offset + max(lo, prefix) - prefix, offset + hi - prefix)
            for lo, hi in pairs if hi > prefix)
    hits = []
    for sid, turns in labels.items():
        for lo, hi in turns:
            if type(lo) is not int or type(hi) is not int or not 0 <= lo < hi:
                raise ValueError("invalid label coordinates")
            intersection = [(max(lo, a)-lo, min(hi, b)-lo) for a, b in by_session[sid]
                            if max(lo, a) < min(hi, b)]
            hits.append((dev.merged_length(intersection, hi-lo), hi-lo))
    return hits


def classify(c, u, d, size):
    if not (0 <= c <= u <= size and 0 <= d <= u):
        raise ValueError("inconsistent stage coverage")
    if d == size:
        return "delivered_full"
    if u == 0:
        return "absent_from_packing_input_windows"
    if u < size:
        return "packing_input_windows_insufficient_for_full_turn"
    if c == size:
        return "candidate_full_but_not_delivered_full"
    return "available_window_bound_not_exact_candidate_full"



def blind_joint_shadow(question, windows, ranked, packing_input, *, budget=dev.TOKEN_BUDGET, limit=dev.ITEM_LIMIT, rank_ablation=False):
    """Compare a ranked prefix with the full *observed whole* candidate pool.

    This is a label-free shadow on immutable public case DBs, not an authorized
    answer packet. Never reconstruct a whole source from partial candidates or
    use the optimistic context-expansion bound as actual evidence.
    """
    from agent_memory.retrieval.analyzer import lexical_terms, query_content_anchors
    from agent_memory.retrieval.joint_selection import JointCandidate, select_joint
    from agent_memory.retrieval.packing import token_estimate

    if not ranked.keys() <= windows.keys() or not ranked.keys() <= packing_input.keys():
        raise ValueError("unverified shadow candidate identity")
    if type(budget) is not int or not 1 <= budget <= dev.TOKEN_BUDGET or type(limit) is not int or not 1 <= limit <= dev.ITEM_LIMIT:
        raise ValueError("invalid shadow budget")
    if type(rank_ablation) is not bool:
        raise ValueError("invalid rank ablation mode")
    pool = [wid for wid, spans in ranked.items()
            if (0, len(windows[wid]["text"])) in map(tuple, spans)]
    if len(pool) > 256:
        raise ValueError("joint shadow candidate limit exceeded")
    anchors = tuple(t for t in query_content_anchors(question) if len(t) <= 128)[:12]
    costs = {wid: token_estimate(windows[wid]["text"]) for wid in pool}
    hits = {wid: set(anchors).intersection(lexical_terms(windows[wid]["text"])) for wid in pool}

    def choose(eligible, *, protected=1, use_joint=True):
        # The existing arms protect one feasible ranked window. The optional
        # ablation protects two or skips coverage optimization altogether.
        chosen = []
        remaining = budget
        for wid in eligible:
            if len(chosen) == min(protected, limit):
                break
            if costs[wid] <= remaining:
                chosen.append(wid)
                remaining -= costs[wid]
        result = None
        if use_joint:
            required = tuple(a for a in anchors if not any(a in hits[wid] for wid in chosen))
            candidates = tuple(
                JointCandidate(wid, i, costs[wid], tuple(a for a in required if a in hits[wid]), rank=i)
                for i, wid in enumerate(eligible)
                if wid not in chosen and any(a in hits[wid] for a in required)
            )
            result = select_joint(candidates, required, budget=remaining, item_limit=limit-len(chosen))
            chosen.extend(result.keys)
            remaining -= result.cost
        for wid in eligible:
            if len(chosen) == limit:
                break
            if wid not in chosen and costs[wid] <= remaining:
                chosen.append(wid)
                remaining -= costs[wid]
        chosen = [wid for wid in eligible if wid in chosen]
        delivered = dev.evidence_result([{"source_ids": [wid], "text": windows[wid]["text"]}
                                         for wid in chosen], windows, token_estimate)
        if delivered["estimated_content_tokens"] > budget or len(chosen) > limit:
            raise ValueError("shadow selection exceeds budget")
        return {"delivery": delivered, "pool_size": len(eligible), "solver_exact": None if result is None else result.exact,
                "lexical_anchors_covered": sum(any(a in hits[wid] for wid in chosen) for a in anchors)}

    arms = {"prefix": choose(pool[:limit]), "full": choose(pool)}
    if rank_ablation:
        arms["rank"] = choose(pool, protected=0, use_joint=False)
        arms["rank_guarded"] = choose(pool, protected=2)
    return arms


async def retrieve_case(question, windows, db, *, packing_version="v2", joint_shadow=False, rank_ablation=False):
    if rank_ablation and not joint_shadow:
        raise ValueError("rank ablation requires joint shadow")
    from agent_memory.composition import build_local_kernel
    from agent_memory.domain import MemoryEvent, MemoryQuery, MemoryScope
    from agent_memory.retrieval.packing import token_estimate
    from .reader_context import core_reader_context

    scope = MemoryScope("public-development-retrieval", session_id="one-case")
    recorder = RecordingReranker(windows)
    kernel = build_local_kernel(db, reranker=recorder, require_delivery_guard=True,
                                packing_version=packing_version)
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
        # Trace collection adds overhead. This is instrumented latency, not a speedup result.
        elapsed = perf_counter() - started
        stages = bundle.retrieval_metadata["retrieval_stages"]
        candidate, ranked = recorder.selected(stages)
        bound = upper_bound(stages["packing_input"], windows)
        result = {"delivery": delivery, "stages": {"candidate_exact": candidate,
            "reranked_exact": ranked, "packing_input_upper_bound": bound,
            "delivered_exact": delivery["window_spans"]}, "ingest_seconds": ingest,
            "instrumented_retrieval_seconds": elapsed, "rerank_rounds": len(recorder.rounds)}
        if joint_shadow:
            result["joint_shadow"] = blind_joint_shadow(question, windows, ranked, bound, rank_ablation=rank_ablation)
        return result
    finally:
        await kernel.close()


async def retrieve(prepared, output, *, window_mode="turn-aligned", joint_shadow=False, rank_ablation=False):
    if type(rank_ablation) is not bool or (rank_ablation and not joint_shadow):
        raise ValueError("rank ablation requires joint shadow")
    protocol = protocol_for_mode(window_mode)
    from .core import core_identity
    from .public_retrieval import sha, DATASET_SHA256, DATASET_REVISION
    selected, manifest = dev.pinned_inputs(prepared)
    queries = dev.read_selected(prepared / "queries.jsonl", selected)
    corpus = dev.read_selected(prepared / "corpus.jsonl", selected)
    identity = core_identity()
    if not identity["git_revision"] or subprocess.check_output([
        "git", "diff", "--name-only", "HEAD", "--", "src", "experiments/public_longmemeval"], text=True).strip():
        raise ValueError("clean pinned checkout required")
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, cid in enumerate(sorted(selected)):
            q = queries[cid]
            if set(q) != {"case_id", "question", "question_date"}:
                raise ValueError("unexpected query fields")
            windows = dev.make_windows(corpus.pop(cid), window_mode=window_mode)
            row = await retrieve_case(q["question"], windows, Path(tmp)/f"case-{i}.sqlite3", joint_shadow=joint_shadow, rank_ablation=rank_ablation)
            rows.append({"case_id": cid, **row})
            print(json.dumps({"completed_cases": i+1}), flush=True)
    dev.write_new(output, {"protocol": protocol, "split": "development", "cases": 50,
        "window_mode": window_mode, "joint_shadow": joint_shadow, "rank_ablation": rank_ablation, "dataset_revision": DATASET_REVISION, "dataset_sha256": DATASET_SHA256,
        "prepared_manifest_sha256": manifest, "core_identity": identity, "runner_sha256": sha(Path(__file__)),
        "estimated_content_token_cap": dev.TOKEN_BUDGET, "item_limit": dev.ITEM_LIMIT,
        "window_token_cap": dev.CHUNK_BUDGET, "model_calls": 0, "model_tokens": 0, "model_api_cost_usd": 0,
        "rows": rows})


def whole_window_feasibility(windows, stages, labels, *, budget=dev.TOKEN_BUDGET, limit=dev.ITEM_LIMIT):
    """Evaluator only: exact whole-window joint coverage versus optimistic pool.

    Never dispatch oracle choices. This excludes arbitrary shorter excerpts and
    semantic sufficiency; infeasibility is specific to complete windows.
    """
    from .v8_window_oracle import feasibility

    def complete_pool(spans):
        if not spans.keys() <= windows.keys():
            raise ValueError("unknown candidate coordinate")
        return {wid: [(0, len(windows[wid]["text"]))]
                for wid, parts in spans.items()
                if dev.merged_length(parts, len(windows[wid]["text"])) == len(windows[wid]["text"])}

    exact = complete_pool(stages["candidate_exact"])
    optimistic = complete_pool(stages["packing_input_upper_bound"])
    if not exact.keys() <= optimistic.keys():
        raise ValueError("candidate outside packing input")
    result = {}
    for name, pool in (("exact_whole", exact), ("optimistic_whole", optimistic)):
        available, maximum, items, cost = feasibility(windows, pool, labels, budget=budget, limit=limit)
        result[name] = dict(available_full_turns=available, max_joint_full_turns=maximum,
                            all_required_items=items, all_required_estimated_tokens=cost)
    return result


def score(prepared, results, data, output, *, whole_window_oracle=False):
    from .answer_turn_coverage import labelled_turn_ranges, turn_coverage
    from .core import core_identity
    from .public_retrieval import DATASET_SHA256, DATASET_REVISION, sha, stable, timestamp
    selected, manifest = dev.pinned_inputs(prepared, score=True)
    run = json.loads(results.read_text(encoding="utf-8"))
    window_mode = window_mode_for_run(run)
    expected = {"protocol": protocol_for_mode(window_mode), "split": "development", "cases": 50,
        "window_mode": window_mode,
        "dataset_revision": DATASET_REVISION, "dataset_sha256": DATASET_SHA256,
        "prepared_manifest_sha256": manifest, "core_identity": core_identity(), "runner_sha256": sha(Path(__file__)),
        "estimated_content_token_cap": dev.TOKEN_BUDGET, "item_limit": dev.ITEM_LIMIT,
        "window_token_cap": dev.CHUNK_BUDGET, "model_calls": 0, "model_tokens": 0, "model_api_cost_usd": 0}
    if any(run[k] != v for k,v in expected.items()) or sha(data) != DATASET_SHA256:
        raise ValueError("run identity mismatch")
    shadow_enabled = run.get("joint_shadow", False)
    if type(shadow_enabled) is not bool:
        raise ValueError("invalid joint shadow mode")
    rank_ablation = run.get("rank_ablation", False)
    if type(rank_ablation) is not bool or (rank_ablation and not shadow_enabled):
        raise ValueError("invalid rank ablation mode")
    arms = ("prefix", "full", "rank", "rank_guarded") if rank_ablation else ("prefix", "full")
    rows = {row["case_id"]: row for row in run["rows"]}
    if len(rows) != len(run["rows"]) or set(rows) != selected:
        raise ValueError("incomplete cohort")
    gold = dev.read_selected(prepared / "gold.evaluator-only.jsonl", selected)
    raw = json.loads(data.read_text(encoding="utf-8"))
    cases = {}
    for record in raw:
        cid = "case-" + stable(record["question_id"])[:24]
        if cid in selected:
            if cid in cases:
                raise ValueError("duplicate evaluator case")
            cases[cid] = record
    if set(cases) != selected:
        raise ValueError("incomplete raw evaluator cases")
    del raw
    summaries = []
    excluded = Counter()
    for cid in sorted(selected):
        record, row = cases.pop(cid), rows[cid]
        if gold[cid]["split"] != "development":
            raise ValueError("holdout not eligible")
        labels, unusable = labelled_turn_ranges(record)
        sessions = [{"source_id": f"session-{i:04d}", "occurred_at": timestamp(date),
                     "turns": [{"role": t["role"], "content": t["content"]} for t in turns
                               if t["role"] in {"user", "assistant"}]}
                    for i,(date,turns) in enumerate(zip(record["haystack_dates"], record["haystack_sessions"], strict=True))]
        windows = dev.make_windows({"case_id": cid, "sessions": sessions}, window_mode=window_mode)
        final = turn_coverage(row["delivery"], windows, labels)
        if set(row["stages"]) != set(STAGES) or row["stages"]["delivered_exact"] != row["delivery"]["window_spans"]:
            raise ValueError("stage mismatch")
        hits = {stage: original_turn_hits(row["stages"][stage], windows, labels) for stage in STAGES}
        if gold[cid]["abstention"] or unusable or not labels:
            excluded["abstention" if gold[cid]["abstention"] else "unusable" if unusable else "missing"] += 1
            continue
        counts = Counter()
        for c,r,u,d in zip(*(hits[s] for s in STAGES), strict=True):
            if len({c[1],r[1],u[1],d[1]}) != 1 or c != r:
                # Default RRF cannot introduce or drop coverage. Fail rather than misattribute.
                raise ValueError("unexpected RRF coverage change")
            counts[classify(c[0],u[0],d[0],d[1])] += 1
        stages = {s: {"any": sum(h>0 for h,n in v)/len(v), "full": sum(h==n for h,n in v)/len(v),
                      "characters": sum(h for h,n in v)/sum(n for h,n in v)} for s,v in hits.items()}
        if abs(stages["delivered_exact"]["full"] - final["labelled_turn_full_fraction"]) > 1e-12:
            raise ValueError("independent final scorer disagreement")
        summary = {"case_id": cid, "question_type": gold[cid]["question_type"],
                   "stages": stages, "labelled_turns": len(hits["delivered_exact"]), "attribution": dict(counts)}
        if whole_window_oracle:
            summary["whole_window_feasibility"] = whole_window_feasibility(windows, row["stages"], labels)
        if shadow_enabled:
            from agent_memory.retrieval.packing import token_estimate
            shadow = row["joint_shadow"]
            if set(shadow) != set(arms):
                raise ValueError("invalid shadow arms")
            summary["joint_shadow"] = {}
            for arm, entry in shadow.items():
                delivered = entry["delivery"]
                spans = delivered["window_spans"]
                for wid, parts in spans.items():
                    if (wid not in row["stages"]["packing_input_upper_bound"]
                            or parts != [[0, len(windows[wid]["text"])]]
                            or parts[0] not in row["stages"]["reranked_exact"].get(wid, [])):
                        raise ValueError("shadow used non-whole or unobserved evidence")
                cost = sum(token_estimate(windows[wid]["text"]) for wid in spans)
                if (cost != delivered["estimated_content_tokens"] or cost > dev.TOKEN_BUDGET
                        or len(spans) != delivered["delivered_items"] or len(spans) > dev.ITEM_LIMIT):
                    raise ValueError("shadow cost or count mismatch")
                turns = original_turn_hits(spans, windows, labels)
                summary["joint_shadow"][arm] = {
                    "full_turns": sum(h == n for h, n in turns),
                    "all_turns": all(h == n for h, n in turns),
                    "estimated_content_tokens": cost,
                    "pool_size": entry["pool_size"],
                    "solver_exact": entry["solver_exact"],
                    "lexical_anchors_covered": entry["lexical_anchors_covered"],
                }
        elif "joint_shadow" in row:
            raise ValueError("unexpected shadow results")
        summaries.append(summary)
    def aggregate(values):
        counts = Counter()
        for row in values:
            counts.update(row["attribution"])
        report = {"cases": len(values), "labelled_turns": sum(row["labelled_turns"] for row in values),
                  "stages": {s:{m:sum(row["stages"][s][m] for row in values)/len(values)
                                 for m in ("any", "full", "characters")} for s in STAGES}, "attribution": dict(counts)}
        if whole_window_oracle:
            report["whole_window_feasibility"] = {
                name: dict(
                    max_joint_full_turns=sum(r["whole_window_feasibility"][name]["max_joint_full_turns"] for r in values),
                    all_turns_feasible_cases=sum(r["whole_window_feasibility"][name]["max_joint_full_turns"] == r["labelled_turns"] for r in values),
                    cases_above_native_delivery=sum(r["whole_window_feasibility"][name]["max_joint_full_turns"] > r["attribution"].get("delivered_full", 0) for r in values),
                    cases_below_native_delivery=sum(r["whole_window_feasibility"][name]["max_joint_full_turns"] < r["attribution"].get("delivered_full", 0) for r in values))
                for name in ("exact_whole", "optimistic_whole")}
        if shadow_enabled:
            report["joint_shadow"] = {
                arm: {
                    "full_turns": sum(r["joint_shadow"][arm]["full_turns"] for r in values),
                    "all_turns_cases": sum(r["joint_shadow"][arm]["all_turns"] for r in values),
                    "improved_vs_native": sum(r["joint_shadow"][arm]["full_turns"] > r["attribution"].get("delivered_full", 0) for r in values),
                    "regressed_vs_native": sum(r["joint_shadow"][arm]["full_turns"] < r["attribution"].get("delivered_full", 0) for r in values),
                    "estimated_content_tokens": sum(r["joint_shadow"][arm]["estimated_content_tokens"] for r in values),
                    "exact_solver_cases": None if arm == "rank" else sum(r["joint_shadow"][arm]["solver_exact"] is True for r in values),
                } for arm in arms}
            report["joint_shadow"]["full_vs_prefix"] = {
                "improved": sum(r["joint_shadow"]["full"]["full_turns"] > r["joint_shadow"]["prefix"]["full_turns"] for r in values),
                "regressed": sum(r["joint_shadow"]["full"]["full_turns"] < r["joint_shadow"]["prefix"]["full_turns"] for r in values)}
            if rank_ablation:
                for arm in ("full", "rank_guarded"):
                    report["joint_shadow"][f"{arm}_vs_rank"] = {
                        "improved": sum(r["joint_shadow"][arm]["full_turns"] > r["joint_shadow"]["rank"]["full_turns"] for r in values),
                        "regressed": sum(r["joint_shadow"][arm]["full_turns"] < r["joint_shadow"]["rank"]["full_turns"] for r in values)}
        return report
    dev.write_new(output, {**expected, "rank_ablation": rank_ablation, "rankings_sha256": sha(results), "excluded": dict(excluded),
        "aggregate": aggregate(summaries), "by_type": {t: aggregate([x for x in summaries if x["question_type"]==t])
            for t in sorted({x["question_type"] for x in summaries})}, "per_case": summaries,
        "limitations": ["Packing input is an optimistic whole-window upper bound, not exact candidate text.",
                        "Candidate-full but final-incomplete does not prove avoidable packing loss under budget.",
                        "Joint shadow is restricted to observed whole ranked windows; no live delivery authorization or semantic sufficiency is claimed.",
                        "No QA, no holdout, no dense or paid calls, instrumented latency is not a performance baseline."]})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("retrieve", "score"):
        a = sub.add_parser(name)
        a.add_argument("--prepared", type=Path, required=True)
        a.add_argument("--output", type=Path, required=True)
        if name == "score":
            a.add_argument("--results", type=Path, required=True)
            a.add_argument("--data", type=Path, required=True)
            a.add_argument("--whole-window-oracle", action="store_true")
        else:
            a.add_argument("--window-mode", choices=dev.WINDOW_MODES, default="turn-aligned")
            a.add_argument("--joint-shadow", action="store_true")
            a.add_argument("--rank-ablation", action="store_true")
    args = p.parse_args()
    if args.command == "retrieve":
        asyncio.run(retrieve(args.prepared, args.output, window_mode=args.window_mode, joint_shadow=args.joint_shadow, rank_ablation=args.rank_ablation))
    else:
        score(args.prepared, args.results, args.data, args.output, whole_window_oracle=args.whole_window_oracle)


if __name__ == "__main__":
    main()
