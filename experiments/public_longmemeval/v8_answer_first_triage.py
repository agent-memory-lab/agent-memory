"""Offline audit of a single frozen R12-F job; no models, labels or new retrieval.

Usage: python -m experiments.public_longmemeval.v8_answer_first_triage [--coverage-only] job.log
The proposal diagnostic is NOT the accuracy of delivered answers.
"""
import argparse
from collections import Counter, defaultdict
import json
import math
import re
from pathlib import Path

from . import v8_active_triage as active
from . import v8_answer_first_score as score
from . import v8_matched_score as matched_score

ARMS = ("bm25", "answer_first")
METERS = ("calls", "input", "output")
LINE = re.compile(r"^(?:[^\t]+\t[^\t]+\t)?(?:\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d)\s+)?"
                  r"ANSWER_FIRST_(COVERAGE|VERDICT|CONTROL|RESULT)\s+(.+)$")
check = active.check


def validate_row(row, semantic):
    check(set(row) == {"case_id", "category", "abstain", "required", "arms"})
    check(re.fullmatch(r"case-[0-9a-f]{24}", row["case_id"]))
    check(type(row["required"]) is int and row["required"] >= 0
          and row["abstain"] is (row["required"] == 0))
    check(set(row["arms"]) == set(ARMS))
    check(row["arms"]["bm25"]["initial_complete"] == row["arms"]["answer_first"]["initial_complete"])
    fields = {*METERS, "probes", "ms", "retrieval_ms", "state", "proposal_status",
              "delivery_status", "initial_complete", "sent_complete", "proposal_cited_complete"}
    for name, a in row["arms"].items():
        cap = 1 if name == "bm25" else 2
        check(set(a) == fields | ({"proposal_verdict"} if semantic else set()))
        check(all(type(a[k]) is int and a[k] >= 0 for k in (*METERS, "probes")))
        check(a["calls"] <= cap and a["probes"] < cap
              and a["calls"] <= a["input"] <= 1024 * a["calls"]
              and a["output"] <= 64 * a["calls"])
        check(all(type(a[k]) in (int, float) and math.isfinite(a[k]) and a[k] >= 0
                  for k in ("ms", "retrieval_ms")) and a["retrieval_ms"] <= a["ms"])
        check(all(type(a[k]) is int and a[k] in (0, 1)
                  for k in ("initial_complete", "sent_complete", "proposal_cited_complete")))
        check(not row["abstain"] or not any(a[k] for k in
              ("initial_complete", "sent_complete", "proposal_cited_complete")))
        check(a["proposal_cited_complete"] <= a["sent_complete"])
        proposed = a["proposal_status"] in ("hypothesis", "abstain")
        check(not proposed or a["calls"] > 0)
        if name == "answer_first":
            check(a["delivery_status"] == "partial")
            check(a["proposal_status"] in ("hypothesis", "abstain", "absent"))
        else:
            check(a["proposal_status"] == a["delivery_status"])
        if semantic:
            verdict = a["proposal_verdict"]
            check(verdict in active.VERDICTS and (verdict != "no_delivery") == proposed)


def audit(lines, cohort, coverage_only=False):
    """Reject partial/mixed runs; only full coverage can be audited without scoring."""
    tables = {"COVERAGE": {}, "VERDICT": {}}
    totals = {}
    for line in lines:
        match = LINE.match(line.lstrip("\ufeff \t"))
        if not match:
            continue
        kind, raw = match.groups()
        row = json.loads(raw)
        if kind in tables:
            validate_row(row, kind == "VERDICT")
            check(row["case_id"] not in tables[kind])
            tables[kind][row["case_id"]] = row
        else:
            check(kind not in totals and row["dataset"] == active.DATASET_SHA256
                  and re.fullmatch(r"[0-9a-f]{64}", row["prediction_sha"]))
            totals[kind] = row
    coverage, verdicts = tables["COVERAGE"], tables["VERDICT"]
    check(len(cohort) == 50 and set(coverage) == cohort and "CONTROL" in totals)
    check(sum(r["abstain"] for r in coverage.values()) == 6
          and sum(r["required"] for r in coverage.values()) == 79)
    check(set(verdicts) <= cohort)
    if not coverage_only:
        check(set(verdicts) == cohort and "RESULT" in totals)
    for key, row in verdicts.items():
        plain = dict(row, arms={name: {k: v for k, v in a.items() if k != "proposal_verdict"}
                                for name, a in row["arms"].items()})
        check(plain == coverage[key])
    for kind, total in totals.items():
        check(total["prediction_sha"] == totals["CONTROL"]["prediction_sha"])
        check(total["formal_gate"] is False and total["qa_accuracy"] is None
              and total["actual_cost"] is None)
        if kind == "RESULT" and coverage_only and set(verdicts) != cohort:
            continue
        rows = list((coverage if kind == "CONTROL" else verdicts).values())
        expected = score.summarize(rows, kind == "RESULT")
        check(all(total[k] == v for k, v in expected.items()))
        physical = {k: sum(r["arms"][name][k] for r in rows for name in ARMS) for k in METERS}
        check(total["reader_usage"] == physical and physical["calls"] <= 150)
        if kind == "CONTROL":
            check(total["judge_usage"] is None)
        else:
            check(type(total["judge_usage"]["requested"]) is int
                  and 0 <= total["judge_usage"]["requested"] <= 100)

    selected = coverage if coverage_only else verdicts
    groups = defaultdict(list)
    for key, row in selected.items():
        a = row["arms"]["answer_first"]
        groups["all"].append(key)
        groups["refusal" if row["abstain"] else "answerable"].append(key)
        if not row["abstain"]:
            groups["initial_label_complete" if a["initial_complete"] else
                   "initial_label_incomplete"].append(key)
            if a["probes"]:
                groups["probe_initial_complete" if a["initial_complete"] else
                       "probe_initial_incomplete"].append(key)
                if not a["initial_complete"] and a["sent_complete"]:
                    groups["probe_completed_labels"].append(key)
        groups["probe" if a["probes"] else "no_probe"].append(key)
        groups["proposal_" + a["proposal_status"]].append(key)
    strata = {}
    for group, ids in groups.items():
        rows = [selected[key] for key in ids]
        value = {"n": len(rows), "extra_reader_tokens":
                 sum(r["arms"]["answer_first"]["input"] + r["arms"]["answer_first"]["output"]
                     - r["arms"]["bm25"]["input"] - r["arms"]["bm25"]["output"] for r in rows)}
        if not coverage_only:
            new, base = ([r["arms"][name]["proposal_verdict"] for r in rows]
                         for name in ("answer_first", "bm25"))
            value["paired"] = matched_score.compare(new, base)
            value["verdicts"] = {name: dict(Counter(r["arms"][name]["proposal_verdict"] for r in rows))
                                 for name in ARMS}
            value["changed"] = {label: [key for key, a, b in zip(ids, new, base, strict=True)
                                         if ("unresolved" in (a, b) if label == "unresolved" else
                                             "unresolved" not in (a, b) and
                                             ((a == "yes" and b != "yes") if label == "repair" else
                                              (b == "yes" and a != "yes")))]
                                for label in ("repair", "regression", "unresolved")}
        strata[group] = value
    return dict(prediction_sha=totals["CONTROL"]["prediction_sha"], judged=not coverage_only,
                formal_gate=False, qa_accuracy=None, strata=strata)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coverage-only", action="store_true")
    parser.add_argument("log", type=Path)
    args = parser.parse_args()
    with args.log.open(encoding="utf-8") as lines:
        result = audit(lines, active.development(), args.coverage_only)
    print(json.dumps(result, allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()
