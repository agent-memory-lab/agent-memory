"""Audit one completed R12-O3 log without model calls, raw answers, or labels.

The same-pool comparison must have equal ranked label coverage, matching
blind-coverage and judge records, and exact logical/physical Reader receipts.
A successful audit is a diagnostic only, never QA acceptance.
"""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import re

from . import v8_shared_shard as shards
from . import v8_matched_score as scoring

ARMS = ("rrf", "reranked")
METERS = ("calls", "input", "output")
LINE = re.compile(r"(?:^|\s)RERANK_(COVERAGE|VERDICT|CONTROL|RESULT) (\{.*\})\s*$")
HASH = re.compile(r"[0-9a-f]{64}")
VERDICTS = {"yes", "no", "unresolved", "no_delivery"}


def need(ok):
    if not ok:
        raise ValueError("invalid or incomplete rerank paired diagnostic")


def meters(v, limit):
    need(all(type(v[k]) is int and v[k] >= 0 for k in METERS))
    n = v["calls"]
    need(n <= limit and n <= v["input"] <= 1024*n and v["output"] <= 64*n)
    return Counter({k: v[k] for k in METERS})


def check_case(row):
    required = row["required"]
    need(type(required) is int and required >= 0 and row["abstain"] is (required == 0))
    need(set(row["arms"]) == set(ARMS) and type(row["shared_reader"]) is bool)
    logical, physical = Counter(), Counter()
    seen = {}
    for name in ARMS:
        a = row["arms"][name]
        used = meters(a, 1)
        need(a["packet_status"] in ("ready", "over_budget", "no_evidence"))
        need(used["calls"] == int(a["packet_status"] == "ready"))
        hits = [a[k+"_hits"] for k in ("cited", "packed", "ranked")]
        need(all(type(x) is int for x in hits) and 0 <= hits[0] <= hits[1] <= hits[2] <= required)
        status, verdict = a["proposal_status"], a["verdict"]
        need(status in ("absent", "invalid", "abstain", "hypothesis") and verdict in VERDICTS)
        need((status == "absent") == (used["calls"] == 0))
        need((verdict == "no_delivery") == (status in ("absent", "invalid")))
        expected = "abstain" if row["abstain"] else "hypothesis"
        strict = verdict if status == expected else "no_delivery" if verdict == "no_delivery" else "no"
        need(a["strict_verdict"] == strict and type(a["strict"]) is int and a["strict"] == int(strict == "yes"))
        if status != "hypothesis":
            need(a["cited_hits"] == 0)
        logical.update(used)
        key = a["prompt_sha256"]
        if used["calls"]:
            need(all(type(a[f]) is str and HASH.fullmatch(a[f]) for f in ("prompt_sha256", "response_sha256")))
            signature = tuple(a[f] for f in (*METERS, "response_sha256", "reader_ms",
                                             "proposal_status", "cited_hits", "verdict", "strict_verdict"))
            if key in seen:
                need(seen[key] == signature)
            else:
                physical.update(used)
                seen[key] = signature
        else:
            need(key is None and a["response_sha256"] is None)
    a, b = (row["arms"][n] for n in ARMS)
    need(a["ranked_hits"] == b["ranked_hits"])
    shared = bool(a["calls"] and b["calls"] and a["prompt_sha256"] == b["prompt_sha256"])
    need(row["shared_reader"] is shared)
    need(logical == meters(row["logical_usage"], 2) and physical == meters(row["physical_usage"], 2))
    return logical, physical


def strip_scores(row):
    return dict(row, arms={n: {k: v for k, v in a.items()
                               if k not in ("verdict", "strict", "strict_verdict")}
                           for n, a in row["arms"].items()})


def check_stage_summaries(rows, control, result):
    """Recompute totals and logical path percentiles from paired rows.

    Label-complete citations are only an observable proxy, not entailment.
    Report logical path time rather than claim independent wall-clock latency.
    """
    diagnostics = {}
    for name in ARMS:
        values = [r["arms"][name] for r in rows]
        counts = Counter()
        for row, arm in zip(rows, values, strict=True):
            for field in ("retrieval_ms", "pack_ms", "reader_ms"):
                value = arm[field]
                need(type(value) in (int, float) and math.isfinite(value) and value >= 0)
            need(arm["calls"] or arm["reader_ms"] == 0)
            for field in (*METERS, "ranked_hits", "packed_hits", "cited_hits"):
                counts[field] += arm[field]
            for field in ("ranked", "packed", "cited"):
                counts[field + "_complete"] += int(
                    bool(row["required"]) and arm[field + "_hits"] == row["required"])
            counts["packet_" + arm["packet_status"]] += 1
            counts["proposal_" + arm["proposal_status"]] += 1
            counts["hypothesis_on_refusal"] += int(row["abstain"] and arm["proposal_status"] == "hypothesis")
            counts["abstain_on_answerable"] += int(not row["abstain"] and arm["proposal_status"] == "abstain")
        times = {}
        for field in ("retrieval_ms", "pack_ms", "reader_ms", "path_ms"):
            ordered = sorted(sum(a[f] for f in ("retrieval_ms", "pack_ms", "reader_ms"))
                             if field == "path_ms" else a[field] for a in values)
            for q in (50, 95):
                times[f"{field}_p{q}"] = ordered[math.ceil(q / 100 * len(ordered)) - 1]
        scored = counts.copy()
        for row, arm in zip(rows, values, strict=True):
            scored["verdict_" + arm["verdict"]] += 1
            scored["yes_and_all_cited"] += int(
                arm["verdict"] == "yes" and bool(row["required"]) and arm["cited_hits"] == row["required"])
        for stage, expected in ((control, counts), (result, scored)):
            stats = stage["arms"][name]
            need(stats["counts"] == dict(expected))
            need(all(stats[key] == value for key, value in times.items()))
        tokens = counts["input"] + counts["output"]
        raw_yes = scored["verdict_yes"]
        strict_yes = sum(a["strict"] for a in values)
        cited_strict = sum(a["strict"] and bool(r["required"]) and a["cited_hits"] == r["required"]
                           for r, a in zip(rows, values, strict=True))
        need(result["arms"][name]["tokens_per_yes"] == (tokens / raw_yes if raw_yes else None))
        per_strict = tokens / strict_yes if strict_yes else None
        need(result["strict_diagnostic"]["arms"][name]["tokens_per_strict"] == per_strict)
        diagnostics[name] = dict(logical_reader_tokens=tokens, tokens_per_strict=per_strict,
                                 strict_with_all_label_citations=cited_strict,
                                 tokens_per_strict_with_all_label_citations=(
                                     tokens / cited_strict if cited_strict else None),
                                 ranked_hits=counts["ranked_hits"], packed_hits=counts["packed_hits"],
                                 cited_hits=counts["cited_hits"], **times)
    return diagnostics


def audit(lines, cohort):
    tables = {"COVERAGE": {}, "VERDICT": {}}
    totals = {}
    for line in lines:
        match = LINE.search(line)
        if not match:
            continue
        kind, payload = match.groups()
        value = json.loads(payload)
        if kind in tables:
            key = value["case_id"]
            need(key not in tables[kind])
            tables[kind][key] = value
        else:
            need(kind not in totals)
            totals[kind] = value
    need(len(cohort) == 50 and all(set(t) == set(cohort) for t in tables.values()))
    need(set(totals) == {"CONTROL", "RESULT"})
    control, result = totals["CONTROL"], totals["RESULT"]
    for field in ("prediction_sha", "reader_usage", "logical_reader_usage", "e5", "reranker"):
        need(control[field] == result[field])
    need(type(result["prediction_sha"]) is str and HASH.fullmatch(result["prediction_sha"]))
    need(control["judge_usage"] is None and control["strict_diagnostic"] is None)
    for s in totals.values():
        need(s["n"] == 50 and s["answerable"] == 44 and s["formal_gate"] is False
             and s["qa_accuracy"] is None and s["actual_cost"] is None)
        need(s["latency_scope"] == "logical_standalone_path_not_end_to_end_wall_clock")
    need((result["e5"]["max_calls"], result["e5"]["max_input"]) == (40000, 12000000))
    need((result["reranker"]["max_calls"], result["reranker"]["max_input"]) == (10000, 8000000))
    eu, ru = result["e5"]["usage"], result["reranker"]["usage"]
    need(all(type(v) is int and v >= 0 for u in (eu, ru) for v in u.values()))
    need(eu.get("attempted_calls", 0) <= 40000 and eu.get("attempted_input", 0) <= 12000000)
    need(ru.get("attempted_calls", 0) <= 10000 and ru.get("attempted_padded_input", 0) <= 8000000)
    logical, physical = Counter(), Counter()
    rows = [tables["VERDICT"][key] for key in sorted(cohort)]
    need(sum(r["abstain"] for r in rows) == 6 and sum(r["required"] for r in rows) == 79)
    for row in rows:
        need(tables["COVERAGE"][row["case_id"]] == strip_scores(row))
        l, p = check_case(row)
        logical.update(l)
        physical.update(p)
    need(logical == meters(result["logical_reader_usage"], 100))
    need(physical == meters(result["reader_usage"], 100))
    stage_metrics = check_stage_summaries(rows, control, result)
    j = result["judge_usage"]
    need(all(type(j[k]) is int and j[k] >= 0 for k in ("requested", *METERS))
         and j["calls"] <= j["requested"] <= 100)
    s = result["strict_diagnostic"]
    need(s["shared_reader"] == sum(r["shared_reader"] for r in rows))
    groups = defaultdict(Counter)
    arms = {}
    for n in ARMS:
        a = [r["arms"][n] for r in rows]
        strict = sum(x["strict"] for x in a)
        answered = sum(r["arms"][n]["strict"] for r in rows if not r["abstain"])
        abstained = strict-answered
        need(s["arms"][n]["strict"] == strict and s["arms"][n]["correct_answer"] == answered
             and s["arms"][n]["correct_refusal"] == abstained
             and s["arms"][n]["unresolved"] == sum(x["strict_verdict"] == "unresolved" for x in a))
        counts = Counter(strict=strict, correct_answer=answered, correct_refusal=abstained)
        for r in rows:
            x, d = r["arms"][n], r["required"]
            if r["abstain"]:
                counts["answer_on_refusal"] += int(x["proposal_status"] == "hypothesis")
                continue
            counts["false_refusal"] += int(x["proposal_status"] == "abstain")
            counts["ranked_complete"] += int(x["ranked_hits"] == d)
            counts["packed_complete"] += int(x["packed_hits"] == d)
            counts["cited_complete"] += int(x["cited_hits"] == d)
            counts["candidate_missing"] += int(x["ranked_hits"] < d)
            counts["pack_missing_from_complete_pool"] += int(x["ranked_hits"] == d and x["packed_hits"] < d)
            counts["complete_pack_not_yes"] += int(x["packed_hits"] == d and not x["strict"])
            counts["complete_citations_wrong"] += int(x["cited_hits"] == d and x["strict_verdict"] == "no")
            counts["complete_citations_unresolved"] += int(x["cited_hits"] == d and x["strict_verdict"] == "unresolved")
            counts["yes_without_complete_labels"] += int(x["packed_hits"] < d and x["strict"])
        arms[n] = dict(counts)
    paired = {}
    for label, subset in (("all", rows), ("answerable", [r for r in rows if not r["abstain"]]),
                          ("refusal", [r for r in rows if r["abstain"]])):
        k = "reranked_minus_rrf/" + label
        paired[k] = scoring.compare([r["arms"]["reranked"]["strict_verdict"] for r in subset],
                                    [r["arms"]["rrf"]["strict_verdict"] for r in subset])
        need(paired[k] == s["paired"][k])
    for r in rows:
        a, b = (r["arms"][n] for n in ARMS)
        d = b["strict"] - a["strict"]
        groups[r["category"]].update(n=1, rrf=a["strict"], reranked=b["strict"],
                                     fix=int(d > 0), regress=int(d < 0))
    return dict(prediction_sha=result["prediction_sha"], arms=arms, paired=paired,
                by_category=dict(groups), shared_reader=s["shared_reader"],
                reader_usage=dict(physical), logical_reader_usage=dict(logical), judge_usage=j,
                stage_metrics=stage_metrics, e5=eu, reranker=ru,
                latency_scope=result["latency_scope"],
                formal_gate=False, qa_accuracy=None, actual_cost=None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.log.read_text(encoding="utf-8-sig").splitlines(), shards.official_cohort()),
                     indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
