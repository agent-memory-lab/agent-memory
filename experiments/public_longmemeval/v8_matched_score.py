"""R12-E offline coverage and injected diagnostic judge, not formal QA."""
from collections import Counter
import json
import math
from pathlib import Path
import sys

from . import v8_matched_qa as matched
from . import v8_active_score as original

CHANNELS = ("proposal", "delivery")


def score_case(arms, gold, classify):
    """Cache only identical status/text within one question."""
    cache, result = {}, {}
    for policy in matched.POLICIES:
        arm = arms[policy]
        result[policy] = {}
        for channel in CHANNELS:
            item = arm["proposal"] if channel == "proposal" else arm
            if item is None or item["status"] not in ("hypothesis", "abstain"):
                result[policy][channel] = "no_delivery"
                continue
            value = item["private_answer"] if item["status"] == "hypothesis" else "ABSTAIN"
            key = (item["status"], value)
            if key not in cache:
                try:
                    yes, status = classify((gold["question_type"], gold["question"],
                                            gold["answer"], value,
                                            "_abs" in gold["question_id"], None), "official")
                except ValueError as exc:
                    if str(exc) not in ("calibration allowance exceeded", "reserved control token"):
                        raise
                    yes, status = None, "unresolved"
                cache[key] = ("yes" if yes else "no") if status == "valid" and type(yes) is bool else "unresolved"
            result[policy][channel] = cache[key]
    return result


def compare(candidate, baseline):
    """Unresolved bounds are not confidence intervals."""
    matched.require(len(candidate) == len(baseline) and bool(candidate))
    allowed = {"yes", "no", "unresolved", "no_delivery"}
    matched.require(all(v in allowed for v in [*candidate, *baseline]))
    deltas, lower, upper = [], 0, 0
    for a, b in zip(candidate, baseline, strict=True):
        av, bv = int(a == "yes"), int(b == "yes")
        lower += av - int(b in ("yes", "unresolved"))
        upper += int(a in ("yes", "unresolved")) - bv
        if "unresolved" not in (a, b):
            deltas.append(av - bv)
    n = len(candidate)
    return dict(n=n, resolved_pairs=len(deltas), resolved=original.paired(deltas),
                full_delta_bounds_pp=[100 * lower / n, 100 * upper / n])


def evaluate(prediction, digest, cohort, data, classify=None):
    seal = matched.read_seal(prediction, digest, cohort)
    truth = {k: g for g in data if (k := "case-" + original.stable(g["question_id"])[:24]) in cohort}
    matched.require(set(truth) == cohort)
    visible = {k: original._visible(g) for k, g in truth.items()}
    matched.validate_seal(seal, cohort, visible)
    required = {}
    for k, g in truth.items():
        abstain = "_abs" in g["question_id"]
        ids, lost = (set(), 0) if abstain else original.labelled_turn_ids(g)
        matched.require(not lost and (abstain or bool(ids)))
        required[k] = ids
    matched.require(sum("_abs" in g["question_id"] for g in truth.values()) == 6
                    and sum(map(len, required.values())) == 79)
    rows = []
    for row in seal["rows"]:
        key, arms = row["case_id"], row["arms"]
        gold = truth[key]
        item = dict(case_id=key, category=gold["question_type"],
                    abstain="_abs" in gold["question_id"], required=len(required[key]), arms={})
        verdicts = score_case(arms, gold, classify) if classify else None
        for policy, arm in arms.items():
            diag = {k: arm[k] for k in (*matched.METERS, "ms", "retrieval_ms", "probes", "state", "recovery")}
            diag["stop"] = arm["stop"] if arm["stop"] in original.STOPS else "other"
            for field in ("initial", "sent", "cited"):
                diag[field + "_complete"] = int(bool(required[key]) and required[key] <= set(arm[field]))
            for channel in CHANNELS:
                value = arm["proposal"] if channel == "proposal" else arm
                diag[channel + "_status"] = value["status"] if value else "absent"
                diag[channel + "_cited_complete"] = int(bool(value and required[key])
                                                       and required[key] <= set(value["cited"]))
                if verdicts:
                    diag[channel + "_verdict"] = verdicts[policy][channel]
            item["arms"][policy] = diag
        rows.append(item)
    return rows, seal["usage"]


def summarize(rows, semantic):
    summary = dict(n=len(rows), formal_gate=False, qa_accuracy=None, actual_cost=None, arms={}, paired={})
    for policy in matched.POLICIES:
        counts = Counter()
        arms = [r["arms"][policy] for r in rows]
        for r, a in zip(rows, arms, strict=True):
            counts.update({k: a[k] for k in (*matched.METERS, "probes", "initial_complete", "sent_complete")})
            for channel in CHANNELS:
                status = a[channel + "_status"]
                counts[channel + "_status_" + status] += 1
                counts[channel + "_hypothesis_on_refusal"] += int(r["abstain"] and status == "hypothesis")
                counts[channel + "_abstain_on_answerable"] += int(not r["abstain"] and status == "abstain")
                if semantic:
                    verdict = a[channel + "_verdict"]
                    counts[channel + "_" + verdict] += 1
                    counts[channel + "_yes_and_all_cited"] += int(verdict == "yes" and a[channel + "_cited_complete"])
        stats = dict(counts=dict(counts))
        for field in ("ms", "retrieval_ms"):
            times = sorted(a[field] for a in arms)
            for q in (50, 95):
                stats[f"{field}_p{q}"] = times[math.ceil(q / 100 * len(times)) - 1]
        if semantic:
            for channel in CHANNELS:
                yes = counts[channel + "_yes"]
                stats[channel + "_tokens_per_yes"] = (counts["input"] + counts["output"]) / yes if yes else None
        summary["arms"][policy] = stats
    if semantic:
        for base in ("review_only", "fixed_probe"):
            for channel in CHANNELS:
                for subset, selected in (("all", rows), ("answerable", [r for r in rows if not r["abstain"]])):
                    field = channel + "_verdict"
                    summary["paired"][f"adaptive_minus_{base}/{channel}/{subset}"] = compare(
                        [r["arms"]["adaptive"][field] for r in selected],
                        [r["arms"][base][field] for r in selected])
    return summary


def main(prediction, digest, data):
    """Coverage-only CLI. Read evaluator labels after verifying the blind seal."""
    pins = original.verify_protocol(original.PROTOCOL_DIR)["artifacts"]
    cohort_file = "development.case-ids.json"
    cohort = set(original._sealed(original.PROTOCOL_DIR / cohort_file, pins[cohort_file]))
    matched.read_seal(prediction, digest, cohort)
    rows, usage = evaluate(prediction, digest, cohort, original._sealed(data, original.DATASET_SHA256))
    for row in rows:
        print("MATCHED_COVERAGE", json.dumps(row, allow_nan=False), flush=True)
    summary = summarize(rows, False)
    summary.update(prediction_sha=digest, reader_usage=usage, judge_usage=None)
    print("MATCHED_CONTROL", json.dumps(summary, allow_nan=False), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]))
