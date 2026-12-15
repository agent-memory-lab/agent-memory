"""Source order of selected turn fragments. Only the evaluator passes labels here."""
from collections import defaultdict

from .development_retrieval import merged_length


def fragments(spans, windows, ranges):
    """Project the original item sequence, not the lossy mapping grouped by window."""
    by_session = defaultdict(list)
    for index, (wid, start, end) in enumerate(spans):
        window = windows[wid]
        merged_length([(start, end)], len(window["text"]))
        prefix = window["prefix_chars"]
        if end > prefix:
            offset = window["body_start"] - prefix
            by_session[window["session_id"]].append((index, offset + max(start, prefix), offset + end))
    for sid, turns in ranges.items():
        selected = by_session.get(sid, ())
        for start, end in turns:
            pieces = [(i, max(lo, start) - start, min(hi, end) - start)
                      for i, lo, hi in selected if hi > start and lo < end]
            yield end - start, pieces


def restore_order(spans, windows, ranges):
    """Group complete turns at their earliest selected slot without adding any text."""
    groups = {}
    for size, parts in fragments(spans, windows, ranges):
        if len(parts) < 2:
            continue
        intervals = [(lo, hi) for _, lo, hi in parts]
        if sum(hi - lo for lo, hi in intervals) != size or merged_length(intervals, size) != size:
            continue
        # Adjacent turns can share an item. Their source-order constraints compose.
        ids = {i for i, _, _ in parts}
        merged = ids.union(*(groups.get(i, ()) for i in ids))
        for i in merged:
            groups[i] = merged

    def position(i):
        wid, start, _ = spans[i]
        window = windows[wid]
        return window["body_start"] + max(0, start - window["prefix_chars"]), i

    result = []
    for i, span in enumerate(spans):
        if i not in groups:
            result.append(span)
        elif i == min(groups[i]):
            result.extend(spans[j] for j in sorted(groups[i], key=position))
    return result


def order_diagnostics(rows, windows, labels):
    """Measure selected spans. Native and BM25 controls lack the original item list."""
    result = {"native": None, "bm25": None}
    for name, spans in rows.items():
        counts = dict(missing=0, partial=0, full=0, reversed=0, interleaved=0, overlap=0, strict_full=0)
        for size, parts in fragments(spans, windows, labels):
            covered = merged_length([(lo, hi) for _, lo, hi in parts], size)
            counts["missing" if not covered else "full" if covered == size else "partial"] += 1
            overlap = sum(hi - lo for _, lo, hi in parts) > covered
            backwards = any(a[1] > b[1] for a, b in zip(parts, parts[1:]))
            interleaved = any(b[0] != a[0] + 1 for a, b in zip(parts, parts[1:]))
            counts["overlap"] += overlap
            counts["reversed"] += backwards
            counts["interleaved"] += interleaved
            counts["strict_full"] += covered == size and not (overlap or backwards or interleaved)
        result[name] = counts
    return result
