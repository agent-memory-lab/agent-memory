"""Research-only rank-discounted portfolio for full, independent raw windows.

No gold, model, retrieval, or external IO. The kernel must apply its normal
final delivery guard after selection. Estimated content budget, not payload tokens.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from math import lcm

MAX_WINDOWS = 60
MAX_ITEMS = 10
MAX_BUDGET = 2048

@dataclass(frozen=True)
class WholeSelection:
    positions: tuple[int, ...]  # zero-based candidate positions
    cost: int
    utility: Fraction


def optimize_whole_windows(costs, *, budget=MAX_BUDGET, limit=MAX_ITEMS, required_positions=()):
    """Exact 0/1 knapsack under item and estimated-content limits.

    Objective sum(1/rank). Ties: smaller cost, fewer items, earlier ranks.
    Required positions are fixed before optimization; infeasible requirements
    raise ValueError. Ranks and objective weights never change.
    Integer score scaling avoids floating-point tie instability. Rank is fixed
    BEFORE filtering; invalid/ineligible windows must not be silently reranked.
    """
    costs = tuple(costs)
    if (type(budget) is not int or not 0 <= budget <= MAX_BUDGET
            or type(limit) is not int or not 0 <= limit <= MAX_ITEMS
            or len(costs) > MAX_WINDOWS
            or any(type(c) is not int or c <= 0 for c in costs)):
        raise ValueError('unsupported portfolio capacity or cost')
    n = len(costs)
    required = tuple(required_positions)
    if (any(type(i) is not int or not 0 <= i < n for i in required)
            or len(set(required)) != len(required)):
        raise ValueError('invalid required positions')
    required = frozenset(required)
    fixed_cost = sum(costs[i] for i in required)
    if len(required) > limit or fixed_cost > budget:
        raise ValueError('required positions exceed capacity')
    scale = lcm(*range(1, n + 1)) if n else 1
    # Seed DP with mandatory evidence; do not compact ranks or re-add anchors.
    fixed_score = sum(scale // (i + 1) for i in required)
    fixed_mask = sum(1 << (n - i - 1) for i in required)
    dp = [{} for _ in range(min(limit, n) + 1)]
    dp[len(required)][fixed_cost] = (fixed_score, fixed_mask)
    for i, cost in enumerate(costs):
        if i in required or fixed_cost + cost > budget:
            continue
        w, flag = scale // (i + 1), 1 << (n - i - 1)
        for count in range(min(limit, n), len(required), -1):
            dest = dp[count]
            for spent, (score, mask) in dp[count - 1].items():
                total = spent + cost
                if total <= budget:
                    proposed = (score + w, mask | flag)
                    if proposed > dest.get(total, (-1, 0)):
                        dest[total] = proposed
    score, negcost, negcount, mask = max(
        (score, -cost, -count, mask)
        for count, states in enumerate(dp)
        for cost, (score, mask) in states.items()
    )
    positions = tuple(i for i in range(n) if mask & (1 << (n - i - 1)))
    return WholeSelection(positions, -negcost, Fraction(score, scale))


def covered_length(spans, size):
    if type(size) is not int or size <= 0:
        raise ValueError('invalid source length')
    total = end = 0
    for lo, hi in sorted(spans):
        if type(lo) is not int or type(hi) is not int or not 0 <= lo < hi <= size:
            raise ValueError('invalid span')
        total += max(0, hi - max(lo, end))
        end = max(end, hi)
    return total


def bundle_utility(ranked_lengths, spans):
    """Previous round's exact objective, with overlap counted once."""
    if not set(spans) <= set(ranked_lengths):
        raise ValueError('bundle outside candidate pool')
    return sum((Fraction(covered_length(spans.get(wid, ()), size), rank * size)
                for rank, (wid, size) in enumerate(ranked_lengths.items(), 1)), Fraction())


def choose_native_portfolio(query, ranked, baseline):
    """Narrow research arm. Call AFTER original v2 + protect_first_match.

    Require independent whole indexed event candidates, no dependencies, no
    scope/history changes. Reuse original MemoryItems; no synthesized spans.
    Unsupported input retains baseline. Local source checks are NOT authority.
    The caller must require the real final delivery guard for both alternatives.
    """
    from agent_memory.domain import Citation, MemoryKind
    from agent_memory.retrieval.candidate_identity import candidate_identity, citation_proof, source_ids
    from agent_memory.retrieval.evidence import SourceEvidence
    from agent_memory.retrieval.packing import NativePackingResult, _indexed_event_span, token_estimate

    ranked = tuple(ranked)
    if (baseline.state or query.valid_at is not None or query.known_at is not None
            or not 0 < query.limit <= MAX_ITEMS or not 0 < query.token_budget <= MAX_BUDGET
            or len(ranked) > MAX_WINDOWS or len({i.id for i in ranked}) != len(ranked)
            or baseline.metadata.get('packing_dependency_groups')):
        return baseline
    parents = {}
    lengths = {}
    for item in ranked:
        if (item.kind != MemoryKind.EVENT or source_ids(item) != (item.id,)
                or item.metadata.get('context_only') is True or item.metadata.get('excerpt')
                or _indexed_event_span(item) is None):
            return baseline
        ev = SourceEvidence.from_item(item, require_revision=True)
        if (ev is None or ev.span.start != 0 or ev.span.end != ev.source_chars
                or not ev.matches_source(item.text, item.text)):
            return baseline
        parents[item.id] = item
        lengths[item.id] = len(item.text)
    spans = {}
    for item in baseline.items:
        parent = parents.get(item.id)
        if (parent is None or item.kind != MemoryKind.EVENT or source_ids(item) != (item.id,)
                or item.metadata.get('context_only') is True):
            return baseline
        ev = SourceEvidence.from_item(item, require_revision=True)
        if (ev is None or ev.revision != parent.metadata.get('source_revision')
                or not ev.matches_source(item.text, parent.text)
                or candidate_identity(item) != candidate_identity(parent)):
            return baseline
        spans.setdefault(item.id, []).append((ev.span.start, ev.span.end))
    if (len(baseline.items) > query.limit or baseline.tokens > query.token_budget
            or baseline.tokens != sum(token_estimate(item.text) for item in baseline.items)):
        return baseline
    before = bundle_utility(lengths, spans)
    # The old post-hoc check discarded the unconstrained optimum even when
    # another, anchor-preserving solution beat the baseline. Express the
    # existing leading-match protection as a hard constraint in the DP.
    from agent_memory.retrieval.packing import _matched_passage
    hit = next((h for item in ranked if (h := _matched_passage(item)) is not None), None)
    required = ()
    if hit is not None:
        ev = SourceEvidence.from_item(hit, require_revision=True)
        if ev is None:
            return baseline
        intervals = [(max(lo, ev.span.start)-ev.span.start, min(hi, ev.span.end)-ev.span.start)
                     for lo, hi in spans.get(hit.id, ()) if max(lo, ev.span.start) < min(hi, ev.span.end)]
        if covered_length(intervals, ev.span.end-ev.span.start) == ev.span.end-ev.span.start:
            required = (next(i for i, item in enumerate(ranked) if item.id == hit.id),)
    costs = [token_estimate(i.text) for i in ranked]
    if any(costs[i] > query.token_budget for i in required):
        return baseline
    selected = optimize_whole_windows(costs, budget=query.token_budget, limit=query.limit,
                                      required_positions=required)
    if selected.utility <= before:
        return baseline
    items = tuple(ranked[i] for i in selected.positions)
    # Do not retain stale baseline proofs/traces. Guard must validate new exact
    # parent evidence against the current authorized snapshot before delivery.
    return NativePackingResult((), items, tuple(Citation(i.id, source_ids(i)) for i in items),
        selected.cost, {'strategy': 'rank-discounted-whole-portfolio/1',
            'packing_contract': {'schema': 'rank-discounted-whole-portfolio/1',
                'experimental': True, 'budget_unit': 'estimated_content_tokens'},
            'coverage': 'partial', 'world_negative': False,
            'citation_spans': tuple(citation_proof(i, source_ids(i)) for i in items),
            'packing_input_count': len(ranked)})
