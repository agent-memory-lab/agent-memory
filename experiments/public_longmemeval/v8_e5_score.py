"""Evaluator-only scoring of host-frozen retrieval and selection controls.

The host pins the trace before exposing labels. Rebuild all lexical candidates,
fusion and deliveries here. Validating a dense model's order itself requires
the separately pinned vector computation, not just the score digest.
"""

from collections import Counter
from hashlib import sha256
from pathlib import Path

from agent_memory.retrieval.model_contracts import digest, hash_value
from agent_memory.retrieval.packing import token_estimate

from . import candidate_attribution as ca, development_retrieval as dev, v8_dense_replay as replay
from .public_retrieval import BlindSession, bm25, sha
from .question_packing_replay import paired_intervals
from .reader_context import equal_evidence_context
from .v8_e5_selection import select
from .v8_window_oracle import feasibility, verify_frozen

ARMS = ("bm25", "rerank", "dense", "fusion")


def _verify(trace, cid, record, query, windows):
    weight = trace["dense_weight"]
    if (type(weight) not in (float, int) or not 0 < weight < 1
            or query["case_id"] != cid or record["case_id"] != cid):
        raise ValueError("invalid replay identity or weight")
    header = dict(protocol=replay.PROTOCOL, case_id=cid, pair_sha256=digest([query, record]),
                  runner_sha256=sha(Path(replay.__file__)), space_id=hash_value(trace["space_id"]),
                  scores_sha256=hash_value(trace["scores_sha256"]), vector_count=len(windows) + 1,
                  window_mode="turn-aligned", candidate_limit=replay.TOP_K, rrf_k=replay.RRF_K,
                  dense_weight=weight, item_limit=dev.ITEM_LIMIT, estimated_content_token_cap=dev.TOKEN_BUDGET,
                  window_token_cap=dev.CHUNK_BUDGET, official_score_equivalent=False)
    verify_frozen({k: v for k, v in trace.items() if k != "arms"}, header)
    rows = trace["arms"]
    if set(rows) != set(ARMS):
        raise ValueError("unexpected retrieval arms")
    ranks = {arm: rows[arm]["candidate_ids"] for arm in ARMS}
    for ids in ranks.values():
        if (type(ids) is not list or len(ids) > replay.TOP_K
                or any(type(k) is not str or k not in windows for k in ids)
                or len(ids) != len(set(ids))):
            raise ValueError("invalid candidate pool")
    pool = [BlindSession(k, w["occurred_at"], w["text"]) for k, w in windows.items()]
    lexical = bm25(query["question"], pool, replay.TOP_K)
    if (ranks["bm25"] != lexical or set(ranks["rerank"]) != set(lexical)
            or ranks["fusion"] != replay._fusion(lexical, ranks["dense"], weight)):
        raise ValueError("inconsistent retrieval lanes")

    expected = {}
    for name, ids in ranks.items():
        items = [{"id": k, "text": windows[k]["text"], "source_ids": [k]} for k in ids]
        ctx = equal_evidence_context(items, token_budget=dev.TOKEN_BUDGET, item_limit=dev.ITEM_LIMIT)
        delivery = dev.evidence_result(ctx.delivered, windows, token_estimate)
        baseline = expected.get("bm25", delivery)["window_spans"]
        spans = delivery["window_spans"]
        expected[name] = dict(delivery, candidate_ids=ids, reader_sha256=sha256(ctx.context.encode()).hexdigest(),
                              added_windows=[k for k in spans if k not in baseline],
                              displaced_windows=[k for k in baseline if k not in spans])
    verify_frozen(rows, expected)
    # The older BM25 control can fill residual budget from beyond the top 60.
    control = dev.bm25_arm(query["question"], windows)
    return control["window_spans"]


def _summarize(cases, groups):
    metrics = {}
    for arm in cases[0]["scores"]:
        values = [case["scores"][arm] for case in cases]
        total = len(cases)
        rates = [v["full"] / c["turns"] for c, v in zip(cases, values, strict=True)]
        available = [v["candidate_full"] / c["turns"] for c, v in zip(cases, values, strict=True)]
        stats = dict(turns=sum(v["full"] for v in values), case_macro=sum(rates) / total,
                     all_full_cases=rates.count(1), session_recall=sum(v["recall"] for v in values) / total,
                     candidate_full_turns=sum(v["candidate_full"] for v in values),
                     candidate_all_full_cases=available.count(1), candidate_case_macro=sum(available) / total,
                     mean_estimated_tokens=sum(v["tokens"] for v in values) / total,
                     added_windows=sum(v["added_windows"] for v in values),
                     displaced_windows=sum(v["displaced_windows"] for v in values))
        possible = sum(v["budget_max"] for v in values)
        available_turns = stats["candidate_full_turns"]
        stats["budget_max_turns"] = possible
        stats["lost_turns"] = dict(
            missing_candidates=sum(c["turns"] for c in cases) - available_turns,
            whole_window_limits=available_turns - possible,
            feasible_not_selected=possible - stats["turns"],
        )
        controls = [] if arm == "bm25" else ["bm25"]
        if arm == "fusion_turn":
            controls.extend(("fusion", "bm25_turn"))
        if arm.startswith("bm25_complete_turn"):
            controls.append("bm25_turn")
        if arm.startswith("fusion_complete_turn"):
            controls.extend(("fusion", "fusion_turn", arm.replace("fusion_", "bm25_", 1)))
        for reference in controls:
            paired = []
            for case, rate, group in zip(cases, rates, groups, strict=True):
                other = case["scores"][reference]["full"] / case["turns"]
                paired.append((group, (rate - other, int(rate == 1) - int(other == 1))))
            stats["vs_" + reference] = dict(
                improved=sum(d[0] > 0 for _, d in paired), regressed=sum(d[0] < 0 for _, d in paired),
                fixed_cases=sum(d[1] > 0 for _, d in paired), broken_cases=sum(d[1] < 0 for _, d in paired),
                **paired_intervals(paired, names=("case_macro", "all_full_cases_rate")))
        metrics[arm] = stats
    return metrics


def _coverage(row, windows, turns, n):
    candidates = {k: [(0, len(windows[k]["text"]))] for k in row["candidate_ids"]}
    spans = row["window_spans"]
    if not spans.keys() <= candidates.keys():
        raise ValueError("delivery outside candidate pool")
    available, maximum, _, _ = feasibility(windows, candidates, turns)
    pool = ca.original_turn_hits(candidates, windows, turns)
    delivered = ca.original_turn_hits(spans, windows, turns)
    full = sum(h == size for h, size in delivered)
    if available != sum(h == size for h, size in pool) or not 0 <= full <= maximum <= available <= n:
        raise ValueError("inconsistent evidence bounds")
    return dict(candidate_full=available, budget_max=maximum, full=full)


def score_cases(traces, records, gold, labels, clusters, *, queries, selections=None, include_groups=False):
    """Inputs are the exact blind projection, frozen traces and validated scoring projection."""
    if not traces or any(m.keys() != traces.keys() for m in (records, gold, labels, clusters, queries)):
        raise ValueError("incomplete scoring cohort")
    cases, groups, excluded, spaces = [], [], Counter(), set()
    if type(include_groups) is not bool or (include_groups and selections is None):
        raise ValueError("group arms require frozen selections")
    if selections is not None and selections.keys() != traces.keys():
        raise ValueError("incomplete frozen selection cohort")
    differences = scored_differences = unlimited_turns = unlimited_cases = 0
    for index, cid in enumerate(sorted(traces), 1):
        trace = traces[cid]
        windows = dev.make_windows(records[cid], window_mode="turn-aligned")
        control = _verify(trace, cid, records[cid], queries[cid], windows)
        rows = dict(trace["arms"])
        baseline = rows["bm25"]["window_spans"]
        changed = digest(control) != digest(baseline)
        differences += changed
        if selections is not None:
            extra = selections[cid]
            verify_frozen(extra, select(records[cid], queries[cid], windows, rows,
                                         include_groups=include_groups))
            rows.update(extra)
        spaces.add((trace["space_id"], trace["dense_weight"]))
        if len(spaces) != 1:
            raise ValueError("mixed vector space or fusion weights")
        turns, unusable = labels[cid]
        if gold[cid]["abstention"] or unusable or not turns:
            excluded["abstention" if gold[cid]["abstention"] else "unusable" if unusable else "missing"] += 1
            continue
        answer_ids = set(gold[cid]["answer_source_ids"])
        n = sum(map(len, turns.values()))
        if not answer_ids or not clusters[cid] or not n:
            raise ValueError("missing scoring evidence")
        # The pinned development split has at most five labels per case.
        # Bound the evaluator's subset enumeration even for malformed inputs.
        if n > 5:
            raise ValueError("too many development labels")
        scored_differences += changed
        hits = sum(a == b for a, b in ca.original_turn_hits(control, windows, turns))
        unlimited_turns += hits
        unlimited_cases += hits == n
        scores = {}
        for name, row in rows.items():
            spans = row["window_spans"]
            scores[name] = dict(**_coverage(row, windows, turns, n),
                                recall=len(answer_ids.intersection(row["ranking"])) / len(answer_ids),
                                tokens=row["estimated_content_tokens"],
                                added_windows=len(spans.keys() - baseline.keys()),
                                displaced_windows=len(baseline.keys() - spans.keys()))
        cases.append(dict(index=index, turns=n, scores=scores, bm25_unlimited_full=hits,
                          bm25_depth_changed=changed))
        groups.append(clusters[cid])
    if not cases:
        raise ValueError("no scoreable development cases")
    return dict(cases=len(cases), labelled_turns=sum(c["turns"] for c in cases),
                excluded=dict(excluded), metrics=_summarize(cases, groups), per_case=cases,
                bm25_unlimited_delivery_differences=differences,
                bm25_unlimited=dict(scored_differences=scored_differences,
                                    excluded_differences=differences - scored_differences,
                                    turns=unlimited_turns, all_full_cases=unlimited_cases),
                answer_accuracy=None, quality_acceptance=False)
