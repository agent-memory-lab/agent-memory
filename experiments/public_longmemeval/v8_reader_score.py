"""R12-G independent scoring of frozen, same-packet Reader proposals.

Coverage is offline by default. Gold and judge inputs are evaluator-only;
no answer text is printed. This is diagnostic, never formal QA or delivery.
"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path

from . import v8_active_score as original
from . import v8_matched_qa as matched
from . import v8_matched_score as scoring
from . import v8_reader_blind as experiment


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
        refusal = "_abs" in g["question_id"]
        ids, lost = (set(), 0) if refusal else original.labelled_turn_ids(g)
        matched.require(not lost and (refusal or bool(ids)))
        labels[key] = ids
    matched.require(sum("_abs" in g["question_id"] for g in truth.values()) == 6
                    and sum(map(len, labels.values())) == 79)
    rows = []
    for row in seal["rows"]:
        key, arms = row["case_id"], row["arms"]
        g, required = truth[key], labels[key]
        refusal = "_abs" in g["question_id"]
        packet_complete = int(bool(required) and required <= set(row["packet"]))
        result = dict(case_id=key, category=g["question_type"], abstain=refusal,
                      required=len(required), packet_status=row["status"],
                      packet_complete=packet_complete, retrieval_ms=row["retrieval_ms"], arms={})
        cache = {}
        for name in experiment.ARMS:
            proposal = arms.get(name)
            status = proposal["status"] if proposal else "absent"
            a = {k: proposal[k] if proposal else 0 for k in (*matched.METERS, "ms")}
            a.update(proposal_status=status, delivery_status="partial",
                     sent_complete=int(bool(proposal) and packet_complete),
                     proposal_cited_complete=int(bool(required and proposal)
                                                 and required <= set(proposal["cited"])))
            receipt = proposal.get("physical_receipt") if proposal else None
            if receipt is not None:
                a.update(finish_reason=receipt["finish_reason"],
                         adapter_discarded=receipt["adapter_discarded"])
            if judge is not None:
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
                   answerable=sum(not r["abstain"] for r in rows),
                   packet_status=dict(Counter(r["packet_status"] for r in rows)),
                   packet_complete=sum(r["packet_complete"] for r in rows), arms={})
    for name in experiment.ARMS:
        counts = Counter()
        for r in rows:
            a = r["arms"][name]
            counts.update({k: a[k] for k in (*matched.METERS, "sent_complete")})
            counts["proposal_" + a["proposal_status"]] += 1
            if "finish_reason" in a:
                counts["receipt_observed"] += 1
                counts["finish_" + a["finish_reason"]] += 1
                counts["adapter_discarded"] += int(a["adapter_discarded"])
            counts["hypothesis_on_refusal"] += int(r["abstain"] and a["proposal_status"] == "hypothesis")
            counts["abstain_on_answerable"] += int(not r["abstain"] and a["proposal_status"] == "abstain")
            if semantic:
                counts[a["proposal_verdict"]] += 1
                counts["yes_and_all_cited"] += int(a["proposal_verdict"] == "yes" and a["proposal_cited_complete"])
        arm = dict(counts=dict(counts))
        # Reader-only latency: do not report skipped calls as zero-latency inference.
        times = sorted(r["arms"][name]["ms"] for r in rows if r["arms"][name]["calls"])
        for q in (50, 95):
            arm[f"reader_ms_p{q}"] = times[math.ceil(q / 100 * len(times)) - 1] if times else None
        arm["reader_latency_n"] = len(times)
        if semantic:
            arm["tokens_per_proposal_yes"] = (counts["input"] + counts["output"]) / counts["yes"] if counts["yes"] else None
        summary["arms"][name] = arm
    if semantic:
        summary["paired_proposals"] = {}
        for subset, selected in (("all", rows), ("answerable", [r for r in rows if not r["abstain"]])):
            if selected:
                summary["paired_proposals"][subset] = scoring.compare(
                    [r["arms"]["guided"]["proposal_verdict"] for r in selected],
                    [r["arms"]["direct"]["proposal_verdict"] for r in selected])
    return summary


def main(prediction, checksum, data, *, upstream=None, judge_weights=None):
    matched.require((upstream is None) == (judge_weights is None))
    pins = original.verify_protocol(original.PROTOCOL_DIR)["artifacts"]
    cohort_file = "development.case-ids.json"
    cohort = set(original._sealed(original.PROTOCOL_DIR / cohort_file, pins[cohort_file]))
    experiment.read_seal(prediction, checksum, cohort)
    judge = scoring.pinned_judge(upstream, judge_weights) if upstream is not None else None
    rows, usage = evaluate(prediction, checksum, cohort, original._sealed(data, original.DATASET_SHA256), judge)
    ledger = judge.ledger() if judge is not None else None
    if ledger is not None:
        matched.require(ledger["requested"] <= experiment.LIMIT)
    for row in rows:
        print("READER_BLIND_VERDICT" if judge is not None else "READER_BLIND_COVERAGE",
              json.dumps(row, allow_nan=False), flush=True)
    summary = summarize(rows, judge is not None)
    summary.update(prediction_sha=checksum, reader_usage=usage, judge_usage=ledger,
                   dataset=original.DATASET_SHA256)
    print("READER_BLIND_RESULT" if judge is not None else "READER_BLIND_CONTROL",
          json.dumps(summary, allow_nan=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prediction", type=Path)
    parser.add_argument("digest")
    parser.add_argument("data", type=Path)
    parser.add_argument("--upstream", type=Path)
    parser.add_argument("--judge-weights", type=Path)
    args = parser.parse_args()
    main(args.prediction, args.digest, args.data, upstream=args.upstream, judge_weights=args.judge_weights)
