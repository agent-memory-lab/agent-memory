"""Evaluator-only V8 diagnostic on the frozen 50-case development split.

The question is whether *one* set of complete retrieved windows can cover all
labelled turn bodies. No selector or Reader receives labels or oracle choices.
"""
import argparse
from collections import Counter
import json
from pathlib import Path

from agent_memory.retrieval.packing import token_estimate
from . import candidate_attribution as ca
from . import development_retrieval as dev
from .answer_turn_coverage import labelled_turn_ranges
from .public_retrieval import DATASET_SHA256, sha, stable
from .question_packing_replay import paired_intervals
from .v8_selection import add_turn_options, eligible, freeze, read_artifact
from .v8_turn_order import order_diagnostics


def feasibility(windows, pool, labels, *, budget=dev.TOKEN_BUDGET, limit=dev.ITEM_LIMIT):
    """Return candidate-full, joint maximum, required count and cost for all turns.

    Turn-aligned source windows partition the transcript body (date prefixes
    are repeated). Every window intersecting a turn is therefore mandatory for
    that turn. Enumerate unions of those sets, not subsets of 60 candidates.
    At most five labelled turns occur in a case on the pinned split.
    """
    eligible(windows, pool)
    costs = {wid: token_estimate(windows[wid]["text"]) for wid in pool}

    required = []
    for session, turns in labels.items():
        for start, end in turns:
            if type(start) is not int or type(end) is not int or not 0 <= start < end:
                raise ValueError("invalid turn")
            pieces = {}
            for wid, w in windows.items():
                if w["session_id"] != session:
                    continue
                lo = w["body_start"]
                hi = lo + len(w["text"]) - w["prefix_chars"]
                if max(lo, start) < min(hi, end):
                    pieces[wid] = (max(lo, start) - start, min(hi, end) - start)
            if (dev.merged_length(pieces.values(), end - start) != end - start
                    or sum(b - a for a, b in pieces.values()) != end - start):
                raise ValueError("windows must partition the labelled turn")
            required.append(frozenset(pieces))

    available = [group for group in required if group <= costs.keys()]
    choices = {frozenset()}
    for group in available:
        unions = (choice | group for choice in choices)
        choices |= {ids for ids in unions if len(ids) <= limit and sum(costs[i] for i in ids) <= budget}
    maximum = max(sum(group <= choice for group in available) for choice in choices)
    if len(required) != len(available):
        return len(available), maximum, None, None
    needed = frozenset().union(*required)
    return len(available), maximum, len(needed), sum(costs[i] for i in needed)


def delivery(spans, windows):
    items = []
    for wid, start, end in spans:
        text = windows[wid]["text"]
        items.append(dict(text=text[start:end], source_ids=[wid], source_chars=len(text),
                          source_span=dict(unit="characters", start=start, end=end)))
    return dev.evidence_result(items, windows, token_estimate)


def verify_frozen(frozen, replay):
    """Require type-preserving JSON equivalence, not Python numeric equality."""
    def canonical(value):
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if canonical(frozen) != canonical(replay):
        raise ValueError("selection or input changed")


def audit(prepared, candidates, matched, data, selections, *, freeze_selections=None,
          han_turns=False, ordered_turns=False):
    frozen, selected_hash = read_artifact(selections)
    if freeze_selections is not None:
        if han_turns or ordered_turns:
            raise ValueError("custom freeze cannot ignore requested turn options")
        replay, traced, paired = freeze_selections(prepared, candidates, matched)
    else:
        replay, traced, paired = freeze(prepared, candidates, matched, han_turns=han_turns,
                                        ordered_turns=ordered_turns)
    verify_frozen(frozen, replay)
    selected, manifest = set(frozen["rows"]), frozen["prepared_manifest_sha256"]
    if dev.pinned_inputs(prepared, score=True) != (selected, manifest) or sha(data) != DATASET_SHA256:
        raise ValueError("evaluator identity mismatch")
    gold = dev.read_selected(prepared / "gold.evaluator-only.jsonl", selected)
    if any(r["split"] != "development" for r in gold.values()):
        raise ValueError("holdout not eligible")
    records = dev.read_selected(prepared / "corpus.jsonl", selected)
    labels = {}
    for record in json.loads(data.read_bytes()):
        cid = "case-" + stable(record["question_id"])[:24]
        if cid in selected:
            labels[cid] = labelled_turn_ranges(record)
    clusters = {cid: sorted(source for source, ids in gold[cid]["original_source_map"].items()
                            if set(gold[cid]["answer_source_ids"]).intersection(ids))
                for cid in selected if not gold[cid]["abstention"] and not labels[cid][1] and labels[cid][0]}
    result = score_cases(frozen, traced, paired, records, labels, gold, clusters)
    schema = ("v8-development-turn-delivery/1" if han_turns or ordered_turns
              else "v8-development-whole-window-oracle/1")
    return dict(schema=schema, split="development",
                **{k: v for k, v in frozen.items() if k not in ("rows", "schema")},
                evaluator_sha256=sha(Path(__file__)), dataset_sha256=DATASET_SHA256,
                selections_sha256=selected_hash, **result)


def turn_transitions(before, after):
    """Count identity-aligned label transitions, not just net coverage.

    Both lists must come from original_turn_hits over the same ordered labels.
    Export counts only; no source IDs, spans, text, or evaluator labels.
    """
    counts = dict(retained_full=0, lost_full_to_partial=0, lost_full_to_absent=0,
                  gained_full_from_partial=0, gained_full_from_absent=0, neither_full=0)
    for (h, n), (j, m) in zip(before, after, strict=True):
        if n != m or not (0 <= h <= n and 0 <= j <= n and n > 0):
            raise ValueError("unaligned turn coverage")
        if h == n and j == n:
            key = "retained_full"
        elif h == n:
            key = "lost_full_to_partial" if j else "lost_full_to_absent"
        elif j == n:
            key = "gained_full_from_partial" if h else "gained_full_from_absent"
        else:
            key = "neither_full"
        counts[key] += 1
    return counts


def replacement_step_attribution(trace, pool, windows, labels, before, after):
    """Evaluator-only replay of accepted moves on the verified frozen pool.

    Export counts, never label coordinates or source identities. Distinguish
    transient loss from net initial-to-final loss.
    """
    eligible(windows, pool)
    keys = tuple(pool)
    if trace["pool_size"] != len(keys):
        raise ValueError("replacement pool size changed")

    def ids(values):
        if (type(values) is not list
                or any(type(i) is not int or not 0 <= i < len(keys) for i in values)
                or len(set(values)) != len(values)):
            raise ValueError("invalid replacement ordinal")
        return set(values)

    def coverage(chosen):
        spans = {keys[i]: [(0, len(windows[keys[i]]["text"]))] for i in sorted(chosen)}
        if (len(chosen) > trace["limit"]
                or sum(token_estimate(windows[keys[i]]["text"]) for i in chosen) > trace["budget"]):
            raise ValueError("replacement step exceeds budget")
        return ca.original_turn_hits(spans, windows, labels)

    def endpoint(spans):
        if any(k not in pool or list(map(tuple, v)) != [(0, len(windows[k]["text"]))]
               for k, v in spans.items()):
            raise ValueError("replacement endpoint is not a whole window")
        return {i for i, k in enumerate(keys) if k in spans}

    chosen = ids(trace["initial"])
    if chosen != endpoint(before):
        raise ValueError("replacement initial delivery changed")
    protected = ids(trace.get("protected", []))
    if not protected <= chosen:
        raise ValueError("protected window absent from baseline")
    hits = coverage(chosen)
    initial = {i for i, (h, n) in enumerate(hits) if h == n}
    ever_lost = set()
    steps = []
    for step in trace["steps"]:
        removed, added = ids(step["removed"]), ids(step["added"])
        if not removed <= chosen or removed & protected or added & chosen or not added:
            raise ValueError("invalid replacement move")
        chosen = (chosen - removed) | added
        next_hits = coverage(chosen)
        full_before = {i for i, (h, n) in enumerate(hits) if h == n}
        full_after = {i for i, (h, n) in enumerate(next_hits) if h == n}
        ever_lost.update(initial & (full_before - full_after))
        steps.append(dict(full_before=len(full_before), full_after=len(full_after),
                          **turn_transitions(hits, next_hits)))
        hits = next_hits
    if chosen != ids(trace["final"]) or chosen != endpoint(after):
        raise ValueError("replacement final delivery changed")
    final = {i for i, (h, n) in enumerate(hits) if h == n}
    return dict(steps=steps, initially_full_ever_lost=len(ever_lost),
                initially_full_lost_then_restored=len(ever_lost & final),
                initially_full_finally_lost=len(initial - final))


def score_cases(frozen, traced, paired, records, labels, gold, clusters):
    """Shared evaluator-only metric core for legacy and projected data."""
    selected = set(frozen["rows"])
    excluded, cases = Counter(), []
    for cid in sorted(selected):
        turns, unusable = labels[cid]
        if gold[cid]["abstention"] or unusable or not turns:
            excluded["abstention" if gold[cid]["abstention"] else "unusable" if unusable else "missing"] += 1
            continue
        windows = dev.make_windows(records.pop(cid), window_mode="turn-aligned")
        stages = traced[cid]["stages"]
        available, maximum, items_needed, tokens = feasibility(windows, stages["reranked_exact"], turns)
        native = ca.original_turn_hits(stages["delivered_exact"], windows, turns)
        total = len(native)
        delivered = sum(h == n for h, n in native)
        if delivered == total:
            outcome = "native_complete"
        elif available < total:
            outcome = "missing_candidate"
        elif maximum < total:
            outcome = "whole_windows_over_budget"
        else:
            outcome = "feasible_but_incomplete"
        answer_ids = set(gold[cid]["answer_source_ids"])
        arms = {"native": paired[cid, dev.ARMS[1]], "bm25": paired[cid, dev.ARMS[0]]}
        for name, spans in frozen["rows"][cid].items():
            arms[name] = delivery(spans, windows)
        scores, replacement_hits = {}, {}
        for name, row in arms.items():
            hits = native if name == "native" else ca.original_turn_hits(row["window_spans"], windows, turns)
            if name in ("turn_ordered", "turn_replace", "turn_replace_guarded"):
                replacement_hits[name] = hits
            scores[name] = dict(full=sum(h == n for h, n in hits), tokens=row["estimated_content_tokens"],
                                recall=len(answer_ids.intersection(row["ranking"])) / len(answer_ids))
        cases.append(dict(case_id=cid, question_type=gold[cid]["question_type"], outcome=outcome,
                          turns=total, candidate_full=available, whole_window_max=maximum,
                          required_windows=items_needed, required_tokens=tokens,
                          native_partial=sum(0 < h < n for h, n in native), scores=scores))
        if "turn_replace" in replacement_hits:
            transition = turn_transitions(replacement_hits["turn_ordered"], replacement_hits["turn_replace"])
            before = set(arms["turn_ordered"]["window_spans"])
            after = set(arms["turn_replace"]["window_spans"])
            transition.update(windows_removed=len(before - after), windows_added=len(after - before),
                              windows_retained=len(before & after))
            cases[-1]["replacement_transition"] = transition
            if frozen.get("replace_turns"):
                cases[-1]["replacement_step_attribution"] = replacement_step_attribution(
                    frozen["replacement_traces"][cid], stages["reranked_exact"], windows, turns,
                    arms["turn_ordered"]["window_spans"], arms["turn_replace"]["window_spans"])
        if "turn_replace_guarded" in replacement_hits:
            cases[-1]["guarded_replacement_transition"] = turn_transitions(
                replacement_hits["turn_ordered"], replacement_hits["turn_replace_guarded"])
            cases[-1]["guarded_replacement_step_attribution"] = replacement_step_attribution(
                frozen["guarded_replacement_traces"][cid], stages["reranked_exact"], windows, turns,
                arms["turn_ordered"]["window_spans"], arms["turn_replace_guarded"]["window_spans"])
        if frozen.get("ordered_turns"):
            order = order_diagnostics(frozen["rows"][cid], windows, turns)
            for arm, counts in order.items():
                if counts is not None and counts["full"] != scores[arm]["full"]:
                    raise ValueError("turn coverage disagreement")
            cases[-1]["order"] = order
    if not cases:
        raise ValueError("no scoreable development cases")
    metrics = summarize(cases, clusters)
    return dict(cases=len(cases),
                labelled_turns=sum(c["turns"] for c in cases), excluded=dict(excluded),
                outcomes=dict(Counter(c["outcome"] for c in cases)), metrics=metrics,
                model_calls=0, answer_accuracy=None, quality_acceptance=False, per_case=cases)


def summarize(cases, clusters):
    metrics = {}
    for name in cases[0]["scores"]:
        values = [c["scores"][name] for c in cases]
        full = [r["full"] / c["turns"] for r, c in zip(values, cases, strict=True)]
        stats = dict(turns=sum(r["full"] for r in values), case_macro=sum(full) / len(cases),
                     mean_estimated_tokens=sum(r["tokens"] for r in values) / len(cases),
                     all_full_cases=full.count(1), session_recall=sum(r["recall"] for r in values) / len(cases))
        if name == "turn_replace_guarded":
            bases = ("native", "bm25", "turn_ordered", "turn_replace")
        elif name == "turn_replace":
            bases = ("native", "bm25", "turn_ordered")
        else:
            bases = ("native", "bm25", "turn") if name in ("turn_refill", "turn_prefix") else ("native", "bm25")
        for base in bases:
            if name == base:
                continue
            pairs = []
            for c, rate in zip(cases, full, strict=True):
                other = c["scores"][base]["full"] / c["turns"]
                pairs.append((clusters[c["case_id"]], (rate - other, int(rate == 1) - int(other == 1))))
            stats["vs_" + base] = {
                "improved": sum(delta[0] > 0 for _, delta in pairs),
                "regressed": sum(delta[0] < 0 for _, delta in pairs),
                **paired_intervals(pairs, names=("case_macro", "all_full_cases_rate")),
            }
        if "order" in cases[0]:
            counts = [c["order"][name] for c in cases]
            stats["order"] = None
            if counts[0] is not None:
                stats["order"] = {key: sum(row[key] for row in counts) for key in counts[0]}
                stats["order"]["all_strict_cases"] = sum(
                    row["strict_full"] == case["turns"] for row, case in zip(counts, cases, strict=True))
        metrics[name] = stats
    for key in ("candidate_full", "whole_window_max"):
        metrics[key] = dict(turns=sum(c[key] for c in cases),
                            all_full_cases=sum(c[key] == c["turns"] for c in cases),
                            case_macro=sum(c[key] / c["turns"] for c in cases) / len(cases))
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("prepared", "candidates", "matched", "data", "selections", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    add_turn_options(parser)
    args = parser.parse_args()
    report = audit(args.prepared, args.candidates, args.matched, args.data, args.selections,
                   han_turns=args.han_turns, ordered_turns=args.ordered_turns)
    dev.write_new(args.output, report)
    print(json.dumps({k: v for k, v in report.items() if k != "per_case"}))


if __name__ == "__main__":
    main()
