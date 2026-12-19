"""Experimental choice between frozen plans for the same query and candidate pool.

The host binds the query, ordered pool and source revisions. No text, labels,
answer, question category or Reader outputs participate in this decision.
"""
from __future__ import annotations


def needs_expansion(initial):
    """Plan a second time only for a budget failure or a detected dependency."""
    detail = initial["diagnostics"]
    return (initial["status"] == "over_budget" or
            (initial["status"] == "partial" and
             bool(detail["update_ids"] or detail["mandatory_ids"])))


def _intervals(plan, limit):
    spans, tokens = plan["spans"], plan["rendered_tokens"]
    if (type(tokens) is not int or not 0 <= tokens <= limit or
            plan["status"] not in ("partial", "over_budget") or
            bool(spans) != bool(tokens) or bool(spans) != (plan["status"] == "partial")):
        raise ValueError("invalid handoff status or budget")
    by_id = {}
    for key, start, end in spans:
        if (not isinstance(key, str) or not key or key in by_id or
                type(start) is not int or type(end) is not int or not 0 <= start < end):
            raise ValueError("invalid handoff coordinates")
        by_id[key] = (start, end)
    return by_id


def choose_plan(initial, expand):
    """Keep the original plan if extension drops any original interval.

    expand is a lazy zero-argument planning function. It must not dispatch the
    Reader. The receipt counts describe the source planner's tokenizer only.
    """
    before = _intervals(initial, 384)
    if not needs_expansion(initial):
        return initial, "unchanged"
    wider = expand()
    after = _intervals(wider, 512)
    if not after:
        return initial, "infeasible"
    if any(key not in after or after[key][0] > start or after[key][1] < end
           for key, (start, end) in before.items()):
        return initial, "would_drop_evidence"
    if before == after:
        return initial, "no_gain"
    return wider, "expanded"
