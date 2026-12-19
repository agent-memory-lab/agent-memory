"""Experimental choice between frozen plans for the same query and candidate pool.

The host binds the query, ordered pool and source revisions. No text, labels,
answer, question category or Reader outputs participate in this decision.
"""
from __future__ import annotations


def _required(plan):
    detail = plan["diagnostics"]
    keys = detail["update_ids"] + detail["mandatory_ids"]
    if type(keys) is not list or any(type(key) is not str or not key for key in keys):
        raise ValueError("invalid dependency list")
    return set(keys)


def needs_expansion(initial):
    """Plan a second time only for a budget failure or a detected dependency."""
    return initial["status"] == "over_budget" or bool(_required(initial))


def _intervals(plan, limit):
    spans, tokens = plan["spans"], plan["rendered_tokens"]
    if (type(spans) is not list or type(tokens) is not int or not 0 <= tokens <= limit or
            plan["status"] not in ("partial", "over_budget") or
            bool(spans) != bool(tokens) or bool(spans) != (plan["status"] == "partial")):
        raise ValueError("invalid handoff status or budget")
    by_id = {}
    for key, start, end in spans:
        if (not isinstance(key, str) or not key or key in by_id or
                type(start) is not int or type(end) is not int or not 0 <= start < end):
            raise ValueError("invalid handoff coordinates")
        by_id[key] = (start, end)
    required = _required(plan)
    if by_id and not required.issubset(by_id):
        raise ValueError("incomplete dependency group")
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
    if not _required(initial).issubset(after) or any(
            key not in after or after[key][0] > start or after[key][1] < end
            for key, (start, end) in before.items()):
        return initial, "would_drop_evidence"
    if before == after:
        return initial, "no_gain"
    return wider, "expanded"
