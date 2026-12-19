"""Evaluator-only cross-run diagnostics; never import into a selection policy.

Different runs need not have identical rankings. Align only development IDs and
label denominators; report marginal coverage and Reader diagnostics, not a causal
funnel or official QA score.
"""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

DATASET_SHA = "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442"
DEV_IDS_SHA = "d2c0f15a9381d65109e52aae871adc518b48e5e3dddec0e972a56881f3245107"

DEPTHS = ("default8", "candidate8", "candidate16", "candidate32", "candidate64")


def _rows(rows):
    indexed = {row["case_id"]: row for row in rows}
    if len(indexed) != len(rows):
        raise ValueError("duplicate case ID")
    return indexed


def _count(value, cap):
    if type(value) is not int or not 0 <= value <= cap:
        raise ValueError("invalid count")
    return value


def summarize(expected_ids, native, native_score, trace, coverage, labelled):
    ids = set(expected_ids)
    if len(ids) != 50 or len(expected_ids) != 50:
        raise ValueError("expected exactly 50 development IDs")
    if native["dataset_sha256"] != trace["dataset"] or trace["dataset"] != labelled["dataset"]:
        raise ValueError("dataset mismatch")
    if coverage["split"] != "development":
        raise ValueError("not a development report")
    if native["schema"] != "v8-native-candidate-loss/1" or native_score["schema"] != native["schema"]:
        raise ValueError("unsupported candidate report")
    if labelled["schema"] != "v8-labelled-turn-diagnostic/1":
        raise ValueError("unsupported reader report")
    n, t, c, s, l = map(_rows, (native["rows"], trace["rows"], coverage["cases"],
                                 native_score["cases"], labelled["cases"]))
    if set(n) != ids or set(t) != ids or set(c) != ids:
        raise ValueError("development workload mismatch")
    answerable = {i for i in ids if c[i]["labelled_turns"]}
    if len(answerable) != 44 or set(s) != answerable or set(l) != answerable:
        raise ValueError("answerable workload mismatch")
    categories = defaultdict(Counter)
    minimum_depth = Counter()
    ranking_different = 0
    for i in sorted(ids):
        # This is deliberately not a cross-run causal attribution.
        rank_a = [x[0] for x in n[i]["ranking"][:8]]
        rank_b = t[i]["ranking"][:8]
        ranking_different += rank_a != rank_b
        if i not in answerable:
            continue
        required = _count(c[i]["labelled_turns"], 10000)
        if required != l[i]["labelled_turn_count"] or c[i]["category"] != l[i]["category"]:
            raise ValueError("label metadata mismatch")
        group = categories[c[i]["category"]]
        group["questions"] += 1
        group["required_turns"] += required
        first = "not_complete"
        for arm in DEPTHS:
            row = s[i]["arms"][arm]
            if row["required"] != required:
                raise ValueError("candidate label denominator mismatch")
            hits = _count(row["guarded"], required)
            complete = _count(row["complete"], 1)
            if complete != int(hits == required):
                raise ValueError("inconsistent candidate coverage")
            group[arm+"_turns"] += hits
            group[arm+"_complete"] += complete
            if complete and first == "not_complete":
                first = arm
        minimum_depth[first] += 1
        group["handoff512_complete"] += _count(c[i]["handoff_512"]["all_full"], 1)
        group["labelled_reader_dispatched"] += int(l[i]["status"] != "over_budget")
        group["labelled_reader_comparable"] += int(l[i]["literal_comparable"])
        group["labelled_reader_literal_hit"] += _count(l[i]["literal_hit"], 1)
    totals = Counter()
    for group in categories.values():
        totals.update(group)
    return {
        "schema": "v8-cross-run-diagnostic/1",
        "scope": "development evaluator only; independent runs, not causal attribution",
        "dataset": trace["dataset"],
        "cases": len(ids),
        "answerable": len(answerable),
        "abstention": len(ids)-len(answerable),
        "top8_order_different": ranking_different,
        "totals": dict(totals),
        "category": {k: dict(v) for k,v in sorted(categories.items())},
        "first_complete_depth_oracle": dict(minimum_depth),
        "answer_accuracy": None,
        "official_score_equivalent": False,
        "causal_temporal_test": False,
    }


def _load(path):
    raw = path.read_bytes()
    return json.loads(raw), sha256(raw).hexdigest()


def run(depth_dir, reader_dir, dev_ids):
    expected, dev_hash = _load(dev_ids)
    if dev_hash != DEV_IDS_SHA:
        raise ValueError("unexpected frozen development split")
    native, native_hash = _load(depth_dir / "native.json")
    score, _ = _load(depth_dir / "native-coverage.json")
    if native["dataset_sha256"] != DATASET_SHA:
        raise ValueError("unexpected dataset revision")
    trace, trace_hash = _load(reader_dir / "trace.json")
    coverage, _ = _load(reader_dir / "coverage.json")
    _, observation_hash = _load(reader_dir / "capacity-trace.json")
    labelled, _ = _load(reader_dir / "labelled-turn-diagnostic.json")
    if (score["frozen_sha256"] != native_hash or coverage["trace_sha256"] != trace_hash
            or labelled["baseline_sha"] != trace_hash
            or labelled["observation_sha"] != observation_hash):
        raise ValueError("frozen artifact digest mismatch")
    return summarize(expected, native, score, trace, coverage, labelled)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--depth-dir", type=Path, required=True)
    parser.add_argument("--reader-dir", type=Path, required=True)
    parser.add_argument("--dev-ids", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.depth_dir, args.reader_dir, args.dev_ids),
                     ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
