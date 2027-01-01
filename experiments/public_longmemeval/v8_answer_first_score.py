"""Independent diagnostic scoring of frozen R12-F proposals (no formal QA)."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path

from . import v8_active_score as original
from . import v8_answer_first_qa as experiment
from . import v8_matched_qa as matched
from . import v8_matched_score as scoring


def evaluate(prediction, checksum, cohort, data, judge=None):
    seal = experiment.read_seal(prediction, checksum, cohort)
    truth = {}
    for g in data:
        key = "case-" + original.stable(g["question_id"])[:24]
        if key in cohort:
            matched.require(key not in truth)
            truth[key] = g
    matched.require(set(truth) == cohort)
    experiment.validate_seal(seal, cohort, {k: original._visible(g) for k, g in truth.items()})
    labels = {}
    for key, g in truth.items():
        ids, lost = (set(), 0) if "_abs" in g["question_id"] else original.labelled_turn_ids(g)
        matched.require(not lost and (bool(ids) or "_abs" in g["question_id"]))
        labels[key] = ids
    matched.require(sum("_abs" in g["question_id"] for g in truth.values()) == 6
                    and sum(map(len, labels.values())) == 79)
    rows = []
    for row in seal["rows"]:
        key, arms = row["case_id"], row["arms"]
        g, required = truth[key], labels[key]
        refusal = "_abs" in g["question_id"]
        result = dict(case_id=key, category=g["question_type"], abstain=refusal,
                      required=len(required), arms={})
        cache = {}
        for name in experiment.ARMS:
            arm = arms[name]
            proposal = arm if name == "bm25" else arm["proposal"]
            status = proposal["status"] if proposal else "absent"
            a = {k: arm[k] for k in (*matched.METERS, "probes", "ms", "retrieval_ms", "state")}
            a.update(proposal_status=status, delivery_status=arm["status"],
                     initial_complete=int(bool(required) and required <= set(arm["initial"])),
                     sent_complete=int(bool(required) and required <= set(arm["sent"])),
                     proposal_cited_complete=int(bool(required and proposal) and required <= set(proposal["cited"])))
            if judge:
                verdict = "no_delivery"
                if status in ("hypothesis", "abstain"):
                    value = proposal["private_answer"] if status == "hypothesis" else "ABSTAIN"
                    pair = (status, value)
                    if pair not in cache:
                        try:
                            yes, valid = judge((g["question_type"], g["question"], g["answer"],
                                                value, refusal, None), "official")
                        except ValueError as exc:
                            if str(exc) not in ("calibration allowance exceeded", "reserved control token"):
                                raise
                            yes, valid = None, "unresolved"
                        cache[pair] = ("yes" if yes else "no") if valid == "valid" and type(yes) is bool else "unresolved"
                    verdict = cache[pair]
                a["proposal_verdict"] = verdict
            result["arms"][name] = a
        rows.append(result)
    return rows, seal["usage"]


def summarize(rows, semantic):
    summary = dict(n=len(rows), formal_gate=False, qa_accuracy=None, actual_cost=None,
                   answerable=sum(not r["abstain"] for r in rows), arms={})
    for name in experiment.ARMS:
        counts = Counter()
        for r in rows:
            a = r["arms"][name]
            counts.update({k: a[k] for k in (*matched.METERS, "probes", "initial_complete", "sent_complete")})
            counts["proposal_" + a["proposal_status"]] += 1
            counts["delivery_" + a["delivery_status"]] += 1
            counts["hypothesis_on_refusal"] += int(r["abstain"] and a["proposal_status"] == "hypothesis")
            counts["abstain_on_answerable"] += int(not r["abstain"] and a["proposal_status"] == "abstain")
            if semantic:
                counts[a["proposal_verdict"]] += 1
                counts["yes_and_all_cited"] += int(a["proposal_verdict"] == "yes" and a["proposal_cited_complete"])
        arm = dict(counts=dict(counts))
        for field in ("ms", "retrieval_ms"):
            times = sorted(r["arms"][name][field] for r in rows)
            for q in (50, 95):
                arm[f"{field}_p{q}"] = times[math.ceil(q / 100 * len(times)) - 1]
        if semantic:
            arm["tokens_per_proposal_yes"] = (counts["input"] + counts["output"]) / counts["yes"] if counts["yes"] else None
        summary["arms"][name] = arm
    if semantic:
        summary["paired_proposals"] = scoring.compare(
            [r["arms"]["answer_first"]["proposal_verdict"] for r in rows],
            [r["arms"]["bm25"]["proposal_verdict"] for r in rows])
    return summary


def main(prediction, checksum, data, *, upstream=None, judge_weights=None):
    matched.require((upstream is None) == (judge_weights is None))
    pins = original.verify_protocol(original.PROTOCOL_DIR)["artifacts"]
    cohort_file = "development.case-ids.json"
    cohort = set(original._sealed(original.PROTOCOL_DIR / cohort_file, pins[cohort_file]))
    experiment.read_seal(prediction, checksum, cohort)
    judge = scoring.pinned_judge(upstream, judge_weights) if upstream is not None else None
    rows, usage = evaluate(prediction, checksum, cohort, original._sealed(data, original.DATASET_SHA256), judge)
    ledger = judge.ledger() if judge else None
    if ledger:
        matched.require(ledger["requested"] <= 100)
    for row in rows:
        print("ANSWER_FIRST_VERDICT" if judge else "ANSWER_FIRST_COVERAGE", json.dumps(row, allow_nan=False), flush=True)
    summary = summarize(rows, judge is not None)
    summary.update(prediction_sha=checksum, reader_usage=usage, judge_usage=ledger,
                   dataset=original.DATASET_SHA256)
    print("ANSWER_FIRST_RESULT" if judge else "ANSWER_FIRST_CONTROL", json.dumps(summary, allow_nan=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prediction", type=Path)
    parser.add_argument("digest")
    parser.add_argument("data", type=Path)
    parser.add_argument("--upstream", type=Path)
    parser.add_argument("--judge-weights", type=Path)
    args = parser.parse_args()
    main(args.prediction, args.digest, args.data, upstream=args.upstream, judge_weights=args.judge_weights)
