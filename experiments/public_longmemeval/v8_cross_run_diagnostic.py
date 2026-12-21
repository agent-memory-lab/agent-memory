"""Evaluator-only diagnostics for frozen development artifacts.

Only the independent BM25 control shares the candidate-depth experiment's
ordered Top-8. Keep role-prioritized handoffs and labelled probes separate.
"""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

DATASET_SHA = "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442"
DEV_IDS_SHA = "d2c0f15a9381d65109e52aae871adc518b48e5e3dddec0e972a56881f3245107"
READER = "0fc9ddf78a1e988dac52e2dac162b0ede4fd74ab"
SPANQA = "8a0111575f579698cae155af069d4b4db6fbe6a7"
PROTOCOL = "v8-development-turn-reader/15"
DEPTHS = ("default8", "candidate8", "candidate16", "candidate32", "candidate64")
STAGES = ("sent", "delivered", "declared")


def _rows(rows):
    indexed = {row["case_id"]: row for row in rows}
    if len(indexed) != len(rows):
        raise ValueError("duplicate case ID")
    return indexed


def _count(value, cap):
    if type(value) is not int or not 0 <= value <= cap:
        raise ValueError("invalid count")
    return value


def _protocol(native, score, trace, coverage, labelled):
    control = coverage["bm25_native256"]
    if (native["schema"] != "v8-native-candidate-loss/1" or score["schema"] != native["schema"]
            or native["dataset_sha256"] != DATASET_SHA or trace["dataset"] != DATASET_SHA
            or labelled["dataset"] != DATASET_SHA or coverage["split"] != "development"
            or trace["protocol"] != PROTOCOL or coverage["protocol"] != PROTOCOL
            or trace["reader"] != READER or trace["spanqa"] != SPANQA
            or control["reader"] != SPANQA or _count(control["input_cap"], 256) != 256
            or labelled["schema"] != "v8-labelled-turn-diagnostic/1"
            or labelled["reader"] != READER or _count(labelled["input_cap"], 256) != 256
            or _count(labelled["output_cap"], 48) != 48):
        raise ValueError("unexpected development dataset, protocol, model or budget")


def _check_control(native, control, result, required):
    # Compare both ranking and actual guarded pool, even for abstention cases.
    top = native["ranking"][:8]
    sizes = dict(top)
    eligible = [k for k, size in top if size <= 4096]
    if (len(sizes) != len(top) or not top or type(top) is not list
            or any(type(k) is not str or not k or type(n) is not int or n <= 0 for k, n in top)
            or list(sizes) != control["ranking"] or eligible != control["pool"]
            or eligible != native["arms"]["candidate8"]["guarded"]):
        raise ValueError("BM25 ranking or guarded pool drift")

    plan, receipt = control["plan"], control["reader"]
    sent, delivered, declared = (receipt[key] for key in STAGES)
    calls = _count(receipt["calls"], 1)
    tokens = _count(receipt["input"], 256)
    proposal = _count(result["proposal"], 1)
    status = "proposed" if proposal else "abstained" if calls else "over_budget"
    for spans in (plan["spans"], sent, delivered, declared):
        if (type(spans) is not list or len({k for k, _, _ in spans}) != len(spans)
                or any(k not in eligible or type(a) is not int or type(b) is not int
                       or not 0 <= a < b <= sizes[k] for k, a, b in spans)):
            raise ValueError("invalid BM25 coordinates")
    if (plan["status"] != ("partial" if calls else "over_budget")
            or receipt["status"] != status or result["status"] != status
            or sent != plan["spans"] or bool(sent) != bool(calls) or bool(tokens) != bool(calls)
            or _count(plan["tokens"], 256) != tokens or _count(result["input"], 256) != tokens
            or _count(result["calls"], 1) != calls or _count(receipt["output"], 0)
            or _count(result["output"], 0) or delivered != (sent if proposal else [])
            or len(declared) != proposal or any(span not in delivered for span in declared)
            or bool(receipt["literal"]) != bool(proposal)
            or receipt["literal"] != receipt["reader_literal"]
            or _count(result["returns_on_abstention"], 1) != int(not required and proposal)):
        raise ValueError("invalid BM25 plan or Reader receipt")

    pool = _count(result["pool_turns"], min(required, len(eligible)))
    previous = any_previous = pool
    if _count(result["pool_all"], 1) != int(required > 0 and pool == required):
        raise ValueError("invalid BM25 pool coverage")
    for stage in STAGES:
        rec = result[stage]
        any_hits = _count(rec["any_turns"], min(len(receipt[stage]), any_previous))
        full = _count(rec["full_turns"], min(any_hits, previous))
        if (_count(rec["all_full"], 1) != int(required > 0 and full == required)
                or (stage == "delivered" and proposal and rec != result["sent"])
                or (stage == "declared" and declared == delivered and rec != result["delivered"])):
            raise ValueError("invalid BM25 stage coverage")
        previous, any_previous = full, any_hits
    exact = _count(result["exact"], min(proposal, _count(result["comparable"], int(required > 0))))
    if _count(result["exact_all_sources"], 1) != exact * result["declared"]["all_full"]:
        raise ValueError("invalid joint exact and coverage indicator")


def _first_gap(rec):
    if not rec["pool_all"]:
        return "candidate_incomplete"
    if not rec["calls"]:
        return "no_dispatch"
    for stage in STAGES:
        if not rec[stage]["all_full"]:
            return stage + "_incomplete"
    return "declared_complete"


def summarize(expected_ids, native, native_score, trace, coverage, labelled):
    try:
        _protocol(native, native_score, trace, coverage, labelled)
        return _summarize(expected_ids, native, native_score, trace, coverage, labelled)
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError("missing or malformed development artifact field") from exc


def _summarize(expected_ids, native, native_score, trace, coverage, labelled):
    ids = set(expected_ids)
    if len(ids) != 50 or len(expected_ids) != 50 or any(type(i) is not str or not i for i in ids):
        raise ValueError("expected exactly 50 development IDs")
    n, t, c, s, l = map(_rows, (native["rows"], trace["rows"], coverage["cases"],
                                 native_score["cases"], labelled["cases"]))
    if set(n) != ids or set(t) != ids or set(c) != ids:
        raise ValueError("development workload mismatch")
    answerable = {i for i in ids if _count(c[i]["labelled_turns"], 10000)}
    if len(answerable) != 44 or set(s) != answerable or set(l) != answerable:
        raise ValueError("answerable workload mismatch")
    categories = defaultdict(Counter)
    minimum_depth, first_gap, usage = Counter(), Counter(), Counter()
    ranking_different = 0
    for i in sorted(ids):
        required = c[i]["labelled_turns"]
        control, result = t[i]["bm25_native256"], c[i]["bm25_native256"]
        _check_control(n[i], control, result, required)
        role_order = t[i]["ranking"]
        if (type(role_order) is not list or not 1 <= len(role_order) <= 8
                or len(set(role_order)) != len(role_order)
                or any(type(k) is not str or not k for k in role_order)):
            raise ValueError("invalid role-aware ranking")
        ranking_different += control["ranking"] != role_order
        usage.update({k: result[k] for k in ("calls", "input", "proposal", "returns_on_abstention",
                                             "comparable", "exact", "exact_all_sources")})
        if i not in answerable:
            continue
        if (required != _count(l[i]["labelled_turn_count"], 10000)
                or c[i]["category"] != l[i]["category"] or type(c[i]["category"]) is not str
                or not c[i]["category"].strip()
                or type(l[i]["literal_comparable"]) is not bool
                or result["comparable"] != int(l[i]["literal_comparable"])
                or l[i]["status"] not in ("hypothesis", "over_budget", "empty", "abstain")):
            raise ValueError("label metadata mismatch")
        if _count(s[i]["arms"]["candidate8"]["guarded"], required) != result["pool_turns"]:
            raise ValueError("BM25 candidate label count drift")
        first_gap[_first_gap(result)] += 1
        group = categories[c[i]["category"]]
        group["questions"] += 1
        group["required_turns"] += required
        first = "not_complete"
        for arm in DEPTHS:
            row = s[i]["arms"][arm]
            if _count(row["required"], 10000) != required:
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
        comparable = l[i]["literal_comparable"] and l[i]["status"] == "hypothesis"
        group["labelled_reader_literal_hit"] += _count(l[i]["literal_hit"], int(comparable))
    reported = coverage["bm25_native256"]["totals"]
    if any(_count(reported[key], value) != value for key, value in usage.items()):
        raise ValueError("BM25 aggregate receipt drift")
    totals = Counter()
    for group in categories.values():
        totals.update(group)
    return {
        "schema": "v8-cross-run-diagnostic/2",
        "scope": "development only, paired BM25 Top-8, separate role-aware and labelled diagnostics",
        "dataset": trace["dataset"],
        "cases": len(ids),
        "answerable": len(answerable),
        "abstention": len(ids)-len(answerable),
        "top8_order_different": ranking_different,
        "bm25_native256": {"ordered_pools_matched": len(ids), "first_gap": dict(first_gap),
                           "usage_and_literal": dict(usage)},
        "totals": dict(totals),
        "category": {k: dict(v) for k, v in sorted(categories.items())},
        "first_complete_depth_oracle": dict(minimum_depth),
        "answer_accuracy": None,
        "official_score_equivalent": False,
        "causal_temporal_test": False,
    }


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate JSON key")
    return result


def _reject_constant(_):
    raise ValueError("nonfinite JSON value")


def _load(path):
    raw = path.read_bytes()
    return json.loads(raw, object_pairs_hook=_unique, parse_constant=_reject_constant), sha256(raw).hexdigest()


def run(depth_dir, reader_dir, dev_ids):
    expected, dev_hash = _load(dev_ids)
    if dev_hash != DEV_IDS_SHA:
        raise ValueError("unexpected frozen development split")
    native, native_hash = _load(depth_dir / "native.json")
    score, _ = _load(depth_dir / "native-coverage.json")
    trace, trace_hash = _load(reader_dir / "trace.json")
    coverage, _ = _load(reader_dir / "coverage.json")
    observations, observation_hash = _load(reader_dir / "capacity-trace.json")
    labelled, _ = _load(reader_dir / "labelled-turn-diagnostic.json")
    try:
        if (score["frozen_sha256"] != native_hash or coverage["trace_sha256"] != trace_hash
                or labelled["baseline_sha"] != trace_hash
                or observations["schema"] != "v8-reader-capacity/7"
                or observations["dataset"] != DATASET_SHA or observations["reader"] != READER
                or observations["baseline_sha"] != trace_hash
                or _count(observations["input_cap"], 256) != 256
                or _count(observations["output_cap"], 48) != 48
                or set(_rows(observations["rows"])) != set(expected)
                or labelled["observation_sha"] != observation_hash):
            raise ValueError("frozen artifact metadata or digest mismatch")
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError("missing or malformed frozen metadata") from exc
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
