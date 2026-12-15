"""Apply the same blind turn selector to two pre-ranked E5 replay pools."""

from hashlib import sha256

from agent_memory.retrieval.packing import token_estimate

from . import development_retrieval as dev, v8_dense_replay as replay, v8_selection, v8_turn_groups
from .reader_context import equal_evidence_context
from .v8_e5_cpu import DIMENSIONS


def _deliveries(record, question, windows, ids, *, include_groups):
    if (type(ids) is not list or len(ids) > replay.TOP_K
            or any(type(wid) is not str or wid not in windows for wid in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("invalid turn candidate pool")
    # Preserve input order, even if window IDs sort differently. Neither arm
    # gets the other's candidates or any previously delivered reservations.
    pool = {wid: [(0, len(windows[wid]["text"]))] for wid in ids}
    choices = {"turn": v8_selection.select(question, record["sessions"], windows, pool, {})["turn"]}
    if include_groups:
        choices.update(v8_turn_groups.select(question, record["sessions"], windows, pool))
    return {name: _render(windows, ids, pool, spans) for name, spans in choices.items()}


def _render(windows, ids, pool, spans):
    items = []
    for wid, start, end in spans:
        if pool.get(wid) != [(start, end)]:
            raise ValueError("turn selection must deliver whole candidate windows")
        items.append({"id": wid, "text": windows[wid]["text"], "source_ids": [wid]})
    if len({item["id"] for item in items}) != len(items):
        raise ValueError("duplicate turn selection")
    # Use the exact same serialization and content caps as the four rank arms.
    # Any second-pass omission indicates a budget disagreement.
    ctx = equal_evidence_context(items, token_budget=dev.TOKEN_BUDGET, item_limit=dev.ITEM_LIMIT)
    if len(ctx.delivered) != len(items):
        raise ValueError("turn selection exceeds the shared budget")
    return dict(dev.evidence_result(ctx.delivered, windows, token_estimate),
                candidate_ids=list(ids), reader_sha256=sha256(ctx.context.encode()).hexdigest())


def select(record, query, windows, arms, *, include_groups=False):
    """Interleave each pool's original order with BM25 matches on in-pool turns.

    Validate the blind transcript and window coordinates before using its role
    boundaries. Only candidate IDs enter from the original rank traces.
    """
    if type(include_groups) is not bool:
        raise ValueError("invalid group ablation mode")
    if windows != replay._windows(record, query, DIMENSIONS):
        raise ValueError("blind source windows changed")
    result = {}
    for name in ("bm25", "fusion"):
        arm = arms.get(name)
        if not isinstance(arm, dict):
            raise ValueError("missing turn candidate arm")
        choices = _deliveries(record, query["question"], windows, arm.get("candidate_ids"),
                              include_groups=include_groups)
        result.update({name + "_" + mode: row for mode, row in choices.items()})
    return result
