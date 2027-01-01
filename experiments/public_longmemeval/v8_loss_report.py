"""Evaluator-only loss attribution for a pinned V8 development window report.

No Reader, model, raw dataset or gold access. Selection spans are not proof of
what reached a Reader. Extra observations must come from independent checks.
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re

from .development_retrieval import TOKEN_BUDGET, write_new
from .provider_contract import strict_json_loads
from .public_retrieval import DATASET_SHA256, sha
from .v8_preflight import MANIFEST_SHA256, PROTOCOL_DIR
from .v8_selection import CONTROL_SHA256, expected_control


SCHEMAS = ("v8-development-whole-window-oracle/1", "v8-projected-development-oracle/1")
TYPES = ("single-session-user", "single-session-assistant", "single-session-preference",
         "multi-session", "temporal-reasoning", "knowledge-update")
LAYERS = ("L0", "L1", "L2", "L3", "L4", "L5")
CHECKS = {"storage_matches", "delivery_matches", "reading_correct", "answer_correct",
          "refused", "unauthorized_delivery", "judge_disputed"}


def _pinned(path, expected):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError("artifact digest mismatch")
    return strict_json_loads(raw)


def _development_ids():
    pins = _pinned(PROTOCOL_DIR / "manifest.json", MANIFEST_SHA256)["artifacts"]
    name = "development.case-ids.json"
    return set(_pinned(PROTOCOL_DIR / name, pins[name]))


def _check_rows(packet, oracle_digest, ids):
    identity = dict(schema="v8-native-case-checks/1", split="development",
                    oracle_sha256=oracle_digest, arm="native")
    if (not isinstance(packet, dict) or set(packet) != {*identity, "rows"}
            or any(packet[k] != v for k, v in identity.items())
            or not isinstance(packet["rows"], dict) or not packet["rows"].keys() <= ids):
        raise ValueError("observation identity mismatch")
    for row in packet["rows"].values():
        if (not isinstance(row, dict) or not isinstance(row.get("receipt_sha256"), str)
                or not re.fullmatch("[0-9a-f]{64}", row["receipt_sha256"])
                or not row.keys() <= CHECKS | {"receipt_sha256"} or not row.keys() & CHECKS
                or any(type(row[k]) is not bool for k in row.keys() & CHECKS)):
            raise ValueError("invalid observation")
    return packet["rows"]


def _selection(row):
    """Native's own pool can only diagnose Native, never the independent BM25 arm."""
    n, pool, bound, partial = (row[k] for k in (
        "turns", "candidate_full", "whole_window_max", "native_partial"))
    scores = row["scores"]
    full, bm25, turn = (scores[k]["full"] for k in ("native", "bm25", "turn"))
    tokens = scores["native"]["tokens"]
    if (any(type(v) is not int for v in (n, pool, bound, partial, full, bm25, turn, tokens))
            or not 0 <= bound <= pool <= n or not 1 <= n <= 5
            or not 0 <= full <= pool or not 0 <= partial <= n - full
            or not 0 <= bm25 <= n or not 0 <= turn <= bound or not 0 <= tokens <= TOKEN_BUDGET):
        raise ValueError("inconsistent turn or budget counts")
    if full == n:
        outcome = "native_complete"
    elif pool < n:
        outcome = "missing_candidate"
    elif bound < n:
        outcome = "whole_windows_over_budget"
    else:
        outcome = "feasible_but_incomplete"
    if outcome != row["outcome"]:
        raise ValueError("inconsistent oracle outcome")

    reasons = []
    if pool < n:
        reasons.append("missing_candidate")
    if full < pool:
        if bound < pool:
            reasons.append("whole_window_limit")
        if full < bound:
            reasons.append("feasible_selection_gap")
    if partial:
        reasons.append("partial_selected_turn")
    # A partial selection can beat the whole-window oracle. A missing pool
    # turn alone cannot be charged a second time against joint selection.
    selected = full == n if pool == n or full < pool else None
    evidence = dict(turns=n, candidate_full=pool, whole_window_max=bound,
                    native_full=full, native_partial=partial, estimated_tokens=tokens,
                    native_minus_bm25=full - bm25, turn_minus_native=turn - full)
    return pool == n, selected, reasons, evidence


def _diagnose(cid, row, checks):
    layers = dict.fromkeys(LAYERS)
    reasons, evidence = [], {}
    layers["L0"] = checks.get("storage_matches")
    if row is not None:
        layers["L1"], layers["L2"], reasons, evidence = _selection(row)
        layers["L3"] = checks.get("delivery_matches")
        layers["L4"] = checks.get("reading_correct")
    disputed = checks.get("judge_disputed", False)
    answer = None if disputed else checks.get("answer_correct")
    if layers["L4"] is True:
        layers["L5"] = answer
    refused = checks.get("refused")
    refusal = "unknown"
    if refused is not None:
        if row is None:
            refusal = "correct_refusal" if refused else "missed_refusal"
        else:
            refusal = "wrong_refusal" if refused else "answered"
    for key in ("unauthorized_delivery", "judge_disputed"):
        if checks.get(key):
            reasons.append(key)
    if answer is False and layers["L5"] is None:
        reasons.append("incorrect_answer_without_verified_reading")
    failed = [k for k, v in layers.items() if v is False]
    kind = row["question_type"] if row is not None else None
    return dict(case_id=cid, question_type=kind if kind in TYPES else None,
                abstention=row is None, layers=layers, evidence=evidence,
                first_failed_layer=next(iter(failed), None), failed_layers=failed,
                reasons=reasons, refusal=refusal, answer_correct=answer, checks=checks)


def _counts(values):
    observed = [v for v in values if v is not None]
    return dict(passed=sum(observed), observed=len(observed), unknown=len(values) - len(observed))


def diagnose(oracle, *, oracle_sha256, checks=None, checks_sha256=None, control_profile=None):
    """Join independently pinned post-run observations only after cohort checks."""
    report = _pinned(oracle, oracle_sha256)
    ids = _development_ids()
    pin = CONTROL_SHA256 if control_profile is None else expected_control(control_profile)
    if (report.get("control_profile") != control_profile
            or (control_profile is not None and report["schema"] != SCHEMAS[1])
            or report["schema"] not in SCHEMAS or report["split"] != "development"
            or report["dataset_sha256"] != DATASET_SHA256
            or report["control_sha256"] != pin
            or type(report["model_calls"]) is not int or report["model_calls"] != 0
            or report["quality_acceptance"] is not False or report["answer_accuracy"] is not None):
        raise ValueError("unexpected development oracle")
    rows = {r["case_id"]: r for r in report["per_case"]}
    # Older oracle artifacts omit IDs for excluded cases. Their complement is
    # identifiable only if all exclusions have the same, explicit reason.
    absent = len(ids) - len(rows)
    if (not rows or not rows.keys() <= ids or len(rows) != len(report["per_case"])
            or len(rows) != report["cases"] or type(report["cases"]) is not int
            or report["excluded"] != ({"abstention": absent} if absent else {})
            or any(type(v) is not int for v in report["excluded"].values())):
        raise ValueError("foreign, duplicate or unidentifiable development cases")
    if (checks is None) != (checks_sha256 is None):
        raise ValueError("supply checks and digest together")
    extra = {} if checks is None else _check_rows(_pinned(checks, checks_sha256), oracle_sha256, ids)
    cases = [_diagnose(cid, rows.get(cid), extra.get(cid, {})) for cid in sorted(ids)]
    if (type(report["labelled_turns"]) is not int
            or sum(r["turns"] for r in rows.values()) != report["labelled_turns"]):
        raise ValueError("turn total mismatch")
    scored = [c for c in cases if not c["abstention"]]
    layers = {k: _counts([c["layers"][k] for c in (cases if k == "L0" else scored)])
              for k in LAYERS}
    first = Counter(c["first_failed_layer"] or "no_observed_failure" for c in cases)
    comparisons = {}
    for key in ("native_minus_bm25", "turn_minus_native"):
        deltas = [c["evidence"][key] for c in scored]
        comparisons[key] = dict(improved=sum(d > 0 for d in deltas),
                                regressed=sum(d < 0 for d in deltas), tied=deltas.count(0))
    return dict(schema="v8-native-loss-report/1", split="development", cases=len(cases),
                oracle_sha256=oracle_sha256, checks_sha256=checks_sha256,
                evaluator_sha256=sha(Path(__file__)), control_sha256=pin,
                **({"control_profile": control_profile} if control_profile is not None else {}),
                answerable=len(scored), layers=layers, first_failure=dict(first), comparisons=comparisons,
                refusals=dict(Counter(c["refusal"] for c in cases)),
                reasons=dict(Counter(reason for c in cases for reason in c["reasons"])),
                end_to_end=_counts([c["answer_correct"] for c in cases]),
                quality_acceptance=False, model_calls=0, per_case=cases)



def reclassify_selection_only(report):
    """Reclassify a validated, observation-free v1 report without reretrieval.

    Whole-window feasibility is a sufficient witness, not an impossibility
    proof for excerpts. Never promote unbound legacy sidecar observations.
    """
    if report["schema"] != "v8-native-loss-report/1" or report["checks_sha256"] is not None:
        raise ValueError("v2 requires a selection-only validated report")
    cases = []
    for row in report["per_case"]:
        if row["checks"]:
            raise ValueError("v2 does not accept legacy observations")
        layers = dict.fromkeys(LAYERS)
        selection_complete = whole_window_feasible = feasible_selection_gap = None
        if not row["abstention"]:
            n, pool, bound, full = (row["evidence"][k] for k in (
                "turns", "candidate_full", "whole_window_max", "native_full"))
            layers["L1"] = pool == n
            whole_window_feasible = bound == n if pool == n else None
            if full == n or bound == n:
                layers["L2"] = True
            selection_complete = full == n
            feasible_selection_gap = full < bound
            if feasible_selection_gap:
                layers["L3"] = False
        failed = [k for k, v in layers.items() if v is False]
        cases.append(dict(row, layers=layers, first_failed_layer=next(iter(failed), None),
                          failed_layers=failed, selection_complete=selection_complete,
                          whole_window_feasible=whole_window_feasible,
                          feasible_selection_gap=feasible_selection_gap,
                          reader_delivery_verified=None))
    scored = [c for c in cases if not c["abstention"]]
    return dict(report, schema="v8-native-loss-report/2", per_case=cases,
                layers={k: _counts([c["layers"][k] for c in
                                   (cases if k == "L0" else scored)]) for k in LAYERS},
                first_failure=dict(Counter(c["first_failed_layer"] or "no_observed_failure"
                                           for c in cases)),
                feasibility_scope="estimated_content_tokens_whole_window_witness",
                selection_complete=_counts([c["selection_complete"] for c in scored]),
                reader_delivery_verified=_counts([c["reader_delivery_verified"] for c in scored]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--oracle", type=Path, required=True)
    parser.add_argument("--oracle-sha256", required=True)
    parser.add_argument("--checks", type=Path)
    parser.add_argument("--checks-sha256")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report-version", type=int, choices=(1, 2), default=1)
    parser.add_argument("--control-profile", choices=("r11-v2",))
    args = parser.parse_args(argv)
    report = diagnose(args.oracle, oracle_sha256=args.oracle_sha256,
                      checks=args.checks, checks_sha256=args.checks_sha256, control_profile=args.control_profile)
    if args.report_version == 2:
        report = reclassify_selection_only(report)
    write_new(args.output, report)
    print(json.dumps({k: v for k, v in report.items() if k != "per_case"}))


if __name__ == "__main__":
    main()
