"""Evaluator-only labelled-turn coverage; never expose has_answer to retrieval.

Coordinates refer to occurrence-specific all-role transcript bodies. A hit on
an identical message in another session/turn or on a repeated date prefix
cannot satisfy the labelled turn. Labels are not answer-span annotations.
"""
from __future__ import annotations

from collections import defaultdict
import json


def labelled_turn_ranges(raw):
    """Return neutral-session coordinates for nonempty labelled message contents."""
    labels = {}
    unusable = 0
    for index, turns in enumerate(raw["haystack_sessions"]):
        sid = f"session-{index:04d}"
        cursor, kept = 0, 0
        for turn in turns:
            role, content = turn["role"], turn["content"]
            marked = turn.get("has_answer") is True
            if role not in {"user", "assistant"}:
                unusable += int(marked)
                continue
            # Exactly the transcript serialization used by blind_sessions().
            start = cursor + int(kept > 0) + len(role) + 2
            end = start + len(content)
            if marked:
                if content.strip():
                    labels.setdefault(sid, []).append((start, end))
                else:
                    unusable += 1
            cursor, kept = end, kept + 1
    return labels, unusable


def turn_coverage(row, windows, labels):
    """Revalidate positional coverage against the independently rebuilt pool."""
    from .development_retrieval import merged_length, ITEM_LIMIT

    total, covered, body_spans = defaultdict(int), defaultdict(int), defaultdict(list)
    spans = row["window_spans"]
    if not isinstance(spans, dict) or not set(spans).issubset(windows):
        raise ValueError("invalid window span identities")
    if sum(len(items) for items in spans.values()) != row["delivered_items"] or row["delivered_items"] > ITEM_LIMIT:
        raise ValueError("window span/item count mismatch")
    for wid, window in windows.items():
        sid, length = window["session_id"], len(window["text"])
        total[sid] += length
        pairs = spans.get(wid, [])
        covered[sid] += merged_length(pairs, length)
        prefix, cursor = window["prefix_chars"], window["body_start"]
        for lo, hi in pairs:
            if hi > prefix:
                body_spans[sid].append((cursor + max(lo, prefix) - prefix,
                                        cursor + hi - prefix))
    if dict(total) != row["session_window_chars"] or dict(covered) != row["delivered_window_chars"]:
        raise ValueError("window spans disagree with reported session coverage")
    if not labels:
        return None
    sizes, hits = [], []
    for sid, turns in labels.items():
        for lo, hi in turns:
            if not 0 <= lo < hi:
                raise ValueError("invalid labelled turn")
            size = hi - lo
            overlap = [(max(lo, start) - lo, min(hi, end) - lo)
                       for start, end in body_spans[sid] if max(lo, start) < min(hi, end)]
            sizes.append(size)
            hits.append(merged_length(overlap, size))
    return {
        "labelled_turns": len(sizes),
        "labelled_turn_any_fraction": sum(h > 0 for h in hits) / len(hits),
        "labelled_turn_full_fraction": sum(h == n for h, n in zip(hits, sizes, strict=True)) / len(hits),
        "labelled_turn_char_fraction": sum(hits) / sum(sizes),
        "all_labelled_turns_full": float(hits == sizes),
    }


def score_answer_turns(data, selected, run, gold):
    from .public_retrieval import DATASET_SHA256, sha, stable, timestamp
    from .development_retrieval import make_windows, ARMS, window_mode_for_run

    if sha(data) != DATASET_SHA256:
        raise ValueError("raw evaluator dataset does not match pinned bytes")
    raw_rows = json.loads(data.read_text(encoding="utf-8"))
    cases = {}
    for raw in raw_rows:
        cid = "case-" + stable(raw["question_id"])[:24]
        if cid in selected:
            if cid in cases:
                raise ValueError("duplicate raw evaluator case")
            cases[cid] = raw
    if set(cases) != selected:
        raise ValueError("raw evaluator cohort incomplete")
    del raw_rows
    rows = {(row["case_id"], row["arm"]): row for row in run["rows"]}
    by_arm, by_type, per_case = defaultdict(list), defaultdict(list), []
    missing, unusable_cases, abstention = 0, 0, 0
    for cid in sorted(selected):
        raw = cases.pop(cid)
        labels, unusable = labelled_turn_ranges(raw)
        # Rebuild the exact gold-blind input; do not retain has_answer in it.
        sessions = [{"source_id": f"session-{index:04d}", "occurred_at": timestamp(date),
                     "turns": [{"role": t["role"], "content": t["content"]}
                               for t in turns if t["role"] in {"user", "assistant"}]}
                    for index, (date, turns) in enumerate(zip(raw["haystack_dates"], raw["haystack_sessions"], strict=True))]
        windows = make_windows({"case_id": cid, "sessions": sessions}, window_mode=window_mode_for_run(run))
        results = {arm: turn_coverage(rows[(cid, arm)], windows, labels) for arm in ARMS}
        if gold[cid]["abstention"]:
            abstention += 1
        elif unusable:
            unusable_cases += 1
        elif not labels:
            missing += 1
        else:
            for arm, result in results.items():
                by_arm[arm].append(result)
                by_type[(arm, gold[cid]["question_type"])].append(result)
            per_case.append({"case_id": cid, "question_type": gold[cid]["question_type"], "arms": results})

    def aggregate(values):
        return {"scored_cases": len(values), "labelled_turns": sum(x["labelled_turns"] for x in values),
                **({key: sum(row[key] for row in values) / len(values)
                    for key in values[0] if key != "labelled_turns"} if values else {})}

    arms = {arm: {**aggregate(by_arm[arm]),
                  "by_type": {kind: aggregate(values) for (a, kind), values in by_type.items() if a == arm}}
            for arm in ARMS}
    return {"metric": "case-macro/labelled-turn-body-coverage/1", "arms": arms,
            "abstention_not_scored": abstention, "missing_labels_not_scored": missing,
            "unusable_labels_not_scored": unusable_cases, "per_case": per_case}
