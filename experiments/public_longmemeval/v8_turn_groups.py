"""Isolated V8-02 ablation: score only complete turns in frozen candidates.

An accepted turn unit buys all of its windows atomically. Fully selected
matching groups are delivered together in source order. Raw rank fallback
may still carry incidental partial turns; neither arm asserts semantic support
or resolves conflicts. The original selector and its frozen artifact stay intact.
"""
import argparse
from collections import defaultdict
from pathlib import Path

from agent_memory.retrieval.packing import token_estimate
from . import development_retrieval as dev
from .public_retrieval import BlindSession, bm25, sha
from .v8_selection import eligible, freeze as freeze_control


def complete_turns(sessions, windows, pool):
    """Use structured offsets, but never score text from outside the pool."""
    eligible(windows, pool)
    ranges = {}
    for session in sessions:
        sid = session["source_id"]
        if sid in ranges:
            raise ValueError("duplicate session identity")
        offset, turns = 0, []
        for turn in session["turns"]:
            start = offset + len(turn["role"]) + 2
            end = start + len(turn["content"])
            if start < end:
                turns.append((start, end))
            offset = end + 1
        ranges[sid] = turns
    order = {wid: rank for rank, wid in enumerate(pool)}
    parts = defaultdict(list)
    for wid in pool:
        w = windows[wid]
        offset = w["body_start"]
        body = w["text"][w["prefix_chars"]:]
        sid = w["session_id"]
        for start, end in ranges[sid]:
            lo, hi = max(start, offset), min(end, offset + len(body))
            if lo < hi:
                parts[sid, start, end].append((lo, hi, wid, body[lo-offset:hi-offset]))

    ranked = sorted(parts, key=lambda k: (min(order[p[2]] for p in parts[k]), k))
    groups, texts = {}, []
    for identity in ranked:
        _, start, end = identity
        pieces = sorted(parts[identity])
        cursor, complete = start, True
        for lo, hi, _, _ in pieces:
            if lo < cursor:
                raise ValueError("overlapping turn windows")
            if lo != cursor:
                complete = False
            cursor = hi
        if not complete or cursor != end:
            continue
        ids = tuple(p[2] for p in pieces)
        key = f"complete-turn-{len(texts):06d}"
        groups[key] = ids
        texts.append(BlindSession(key, windows[ids[0]]["occurred_at"],
                                  "".join(p[3] for p in pieces)))
    return texts, groups


def _ordered_delivery(windows, chosen, units):
    """Keep selection fixed; emit connected complete groups at their first slot."""
    components = {}
    for unit in units:
        group = set(unit)
        if not group <= chosen.keys():
            continue
        # Adjacent turns may share windows. Merge their ordering constraints.
        merged = group.union(*(components.get(wid, ()) for wid in group))
        for wid in merged:
            components[wid] = merged
    delivered, seen = [], set()
    for wid in chosen:
        if wid in seen:
            continue
        group = components.get(wid, {wid})
        ordered = sorted(group, key=lambda i: (windows[i]["body_start"], i))
        delivered.extend(chosen[i] for i in ordered)
        seen.update(group)
    return delivered


def _pack(windows, pool, units, *, group_first, budget, limit):
    costs = {wid: token_estimate(windows[wid]["text"]) for wid in pool}
    lanes = (iter((wid,) for wid in pool), iter(units))
    chosen, used = {}, 0
    step = int(group_first)
    while len(chosen) < limit:
        unit = None
        for lane in (lanes[step % 2], lanes[1 - step % 2]):
            unit = next((u for u in lane if any(wid not in chosen for wid in u)), None)
            if unit is not None:
                break
        if unit is None:
            break
        step += 1
        new = tuple(dict.fromkeys(wid for wid in unit if wid not in chosen))
        cost = sum(costs[wid] for wid in new)
        if len(chosen) + len(new) > limit or used + cost > budget:
            continue
        for wid in new:
            chosen[wid] = [wid, 0, len(windows[wid]["text"])]
        used += cost
    return _ordered_delivery(windows, chosen, units)


def select(question, sessions, windows, pool, *, budget=None, limit=None):
    """Two separate arms: rank-first control and complete-turn-first priority."""
    budget = dev.TOKEN_BUDGET if budget is None else budget
    limit = dev.ITEM_LIMIT if limit is None else limit
    if (type(budget) is not int or not 0 <= budget <= dev.TOKEN_BUDGET
            or type(limit) is not int or not 0 <= limit <= dev.ITEM_LIMIT):
        raise ValueError("invalid ablation budget")
    turns, groups = complete_turns(sessions, windows, pool)
    hits = bm25(question, turns, len(turns))
    units = tuple(dict.fromkeys(groups[key] for key in hits))
    return {
        name: _pack(windows, pool, units, group_first=first, budget=budget, limit=limit)
        for name, first in (("complete_turn", False), ("complete_turn_first", True))
    }


def freeze(prepared, candidates, matched):
    # Reproduce and retain the original five arms and frozen input checks.
    frozen, traced, paired = freeze_control(prepared, candidates, matched)
    selected, manifest = dev.pinned_inputs(prepared)
    if selected != set(frozen["rows"]) or manifest != frozen["prepared_manifest_sha256"]:
        raise ValueError("development input changed")
    queries = dev.read_selected(prepared / "queries.jsonl", selected)
    records = dev.read_selected(prepared / "corpus.jsonl", selected)
    for cid in sorted(selected):
        record = records.pop(cid)
        windows = dev.make_windows(record, window_mode="turn-aligned")
        if set(queries[cid]) != {"case_id", "question", "question_date"}:
            raise ValueError("unexpected query fields")
        additions = select(queries[cid]["question"], record["sessions"], windows,
                           traced[cid]["stages"]["reranked_exact"])
        if additions.keys() & frozen["rows"][cid].keys():
            raise ValueError("ablation arm collision")
        frozen["rows"][cid].update(additions)
    frozen["schema"] = "v8-blind-turn-groups/1"
    frozen["group_selector_sha256"] = sha(Path(__file__))
    return frozen, traced, paired


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("freeze", "audit"))
    for name in ("prepared", "candidates", "matched", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("data", "selections"):
        parser.add_argument("--" + name, type=Path)
    args = parser.parse_args()
    if args.mode == "freeze":
        if args.data is not None or args.selections is not None:
            parser.error("freeze does not accept evaluator data")
        result, _, _ = freeze(args.prepared, args.candidates, args.matched)
    else:
        if args.data is None or args.selections is None:
            parser.error("audit requires --data and --selections")
        from .v8_window_oracle import audit
        result = audit(args.prepared, args.candidates, args.matched, args.data,
                       args.selections, freeze_selections=freeze)
    dev.write_new(args.output, result)


if __name__ == "__main__":
    main()
