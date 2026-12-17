"""Bounded, label-blind replacement ablation over complete candidate windows."""
from collections import Counter
from itertools import combinations

from agent_memory.retrieval.analyzer import lexical_terms
from agent_memory.retrieval.packing import token_estimate
from . import development_retrieval as dev
from .public_retrieval import bm25
from .v8_turn_groups import complete_turns, _ordered_delivery


def optimize(base, costs, units, weights, *, budget, limit, anchor=None, trace=None):
    """Try one atomic group insertion and at most two evictions per step.

    The lexicographic surrogate is weighted term coverage, distinct-session
    support, then lower estimated cost. It does not certify semantic sufficiency.
    """
    chosen = frozenset(base)
    if (not chosen <= costs.keys() or len(chosen) > limit
            or sum(costs[k] for k in chosen) > budget):
        raise ValueError("invalid replacement baseline")
    if anchor is not None and anchor not in chosen:
        raise ValueError("anchor absent")

    def score(ids):
        terms, support = set(), {}
        for group, matched, sid, rank in units:
            if group <= ids:
                terms.update(matched)
                support[sid] = max(support.get(sid, 0), rank)
        return (sum(weights[t] for t in terms), sum(support.values()),
                -sum(costs[k] for k in ids))

    # Candidate ordinals are local to this frozen pool; no text, terms or source IDs.
    ordinal = {k: i for i, k in enumerate(costs)}
    def indices(ids):
        return sorted(ordinal[k] for k in ids)

    if trace is not None:
        if trace:
            raise ValueError("replacement trace must be empty")
        trace.update(pool_size=len(costs), budget=budget, limit=limit,
                     anchor=None if anchor is None else ordinal[anchor],
                     initial=indices(chosen), initial_score=list(score(chosen)), steps=[])
    stop = "iteration_limit"
    for _ in range(4):
        best, best_score = chosen, score(chosen)
        for group, _, _, _ in units:
            if group <= chosen:
                continue
            removable = tuple(k for k in costs if k in chosen - group and k != anchor)
            for size in range(min(2, len(removable)) + 1):
                for dropped in combinations(removable, size):
                    trial = (chosen - frozenset(dropped)) | group
                    if len(trial) > limit or sum(costs[k] for k in trial) > budget:
                        continue
                    value = score(trial)
                    if value > best_score:
                        best, best_score = trial, value
        if best == chosen:
            stop = "no_strict_improvement"
            break
        if trace is not None:
            trace["steps"].append(dict(removed=indices(chosen - best),
                                       added=indices(best - chosen),
                                       score=list(best_score)))
        chosen = best
    if trace is not None:
        trace.update(final=indices(chosen), stop=stop)
    return chosen


def select(question, sessions, windows, pool, baseline, *, trace=None):
    """Keep fixed retrieval and budgets; do not inspect evaluator fields."""
    costs = {wid: token_estimate(windows[wid]["text"]) for wid in pool}
    base = [wid for wid, start, end in baseline
            if wid in costs and start == 0 and end == len(windows[wid]["text"])]
    if len(base) != len(baseline) or len(set(base)) != len(base):
        raise ValueError("replacement requires complete unique baseline windows")
    turns, groups = complete_turns(sessions, windows, pool)
    query_terms = frozenset(lexical_terms(question))
    matches = {t.source_id: query_terms.intersection(lexical_terms(t.text)) for t in turns}
    df = Counter(term for terms in matches.values() for term in terms)
    weights = {term: max(1, 1000 // count) for term, count in df.items()}
    hits = bm25(question, turns, 24, tokenizer=lexical_terms)
    units = [(frozenset(groups[key]), matches[key], windows[groups[key][0]]["session_id"], 24-i)
             for i, key in enumerate(hits) if matches[key]]
    first = next(iter(pool), None)
    chosen = optimize(base, costs, units, weights, budget=dev.TOKEN_BUDGET,
                      limit=dev.ITEM_LIMIT, anchor=first if first in base else None, trace=trace)
    if chosen == frozenset(base):
        return baseline
    order = [wid for wid in base if wid in chosen] + [wid for wid in pool if wid in chosen and wid not in base]
    rows = {wid: [wid, 0, len(windows[wid]["text"])] for wid in order}
    # Preserve source ordering for every fully selected turn, not just top hits.
    return _ordered_delivery(windows, rows, groups.values())
