"""Local diagnostic only. Consume sealed, validated dev predictions on one runner."""
from collections import Counter
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import random
import sys

ARMS = ("bm25", "dense", "fusion", "no_memory")


def response(item):
    text = item["private_answer"]
    if type(text) is not str or len(text.encode()) > 8192:
        raise ValueError("invalid response")
    digest = sha256(" ".join(text.casefold().split()).encode()).hexdigest() if text else None
    if (digest != item["answer_digest"] or bool(text) != (item["status"] == "hypothesis")
            or item["status"] in ("hypothesis", "abstain") and item["calls"] != 1):
        raise ValueError("response commitment drift")
    return text or ("ABSTAIN" if item["status"] == "abstain" else None)


def evaluate(pair, gold, classify):
    if set(pair) != set(ARMS):
        raise ValueError("incomplete arms")
    result, cache = {}, {}
    for arm in ARMS:
        value = response(pair[arm])
        if value is None:
            result[arm] = "no_delivery"
            continue
        if value not in cache:
            try:
                yes, status = classify((gold["question_type"], gold["question"], gold["answer"],
                                        value, "_abs" in gold["question_id"], None), "official")
                verdict = ("yes" if yes else "no") if status == "valid" else "unresolved"
            except ValueError as exc:
                if str(exc) not in ("calibration allowance exceeded", "reserved control token"):
                    raise
                verdict = "unresolved"
            cache[value] = verdict
        result[arm] = cache[value]
    return result


def paired(values):
    rng = random.Random(20261223)
    n = len(values)
    samples = sorted(100*sum(rng.choices(values, k=n))/n for _ in range(20000))
    return dict(n=n, gains=values.count(1), losses=values.count(-1), delta_pp=100*sum(values)/n,
                exploratory_case_ci95_pp=[samples[500], samples[19499]])


def main(root, prediction_sha, report_sha, data, upstream):
    from .public_retrieval import DATASET_SHA256, sha, stable
    from . import v8_gpt_oss_official_probe as rubric
    from . import v8_gpt_oss_obligation_judge as runner
    pred, report = root/"predictions.json", root/"report.json"
    if (sha(data), sha(pred), sha(report)) != (DATASET_SHA256, prediction_sha, report_sha):
        raise ValueError("frozen files changed")
    seal, control = json.loads(pred.read_bytes()), json.loads(report.read_bytes())
    rows = {r["case_id"]: r["arms"] for r in seal["rows"]}
    cases = control["cases"]
    ids = {r["case_id"] for r in cases}
    if (len(cases) != 50 or len(ids) != 50 or set(rows) != ids or len(seal["rows"]) != 50
            or control["prediction_sha256"] != prediction_sha
            or control["candidate_sha256"] != seal["retrieval_sha256"]):
        raise ValueError("validated cohort drift")
    truth = {k:r for r in json.loads(data.read_bytes())
             if (k:="case-"+stable(r["question_id"])[:24]) in ids}
    if set(truth) != ids or sum("_abs" in r["question_id"] for r in truth.values()) != 6:
        raise ValueError("cohort labels drift")
    official = rubric.load_prompt(upstream)
    classify, usage = runner.open_classifier(root/"gpt-oss-20b-mxfp4.gguf", 200,
        lambda row, axis: rubric.build_payload(official, row, axis), case_sensitive=False)
    totals = {a:Counter() for a in ARMS}
    for i, case in enumerate(cases):
        key = case["case_id"]
        verdicts = evaluate(rows[key], truth.pop(key), classify)
        for arm, result in verdicts.items():
            entry = case["arms"][arm]
            entry["diagnostic_verdict"] = result
            totals[arm].update([result])
            totals[arm].update(tokens=entry["input"]+entry["output"],
                abstain_on_answerable=int(not case["abstain"] and entry["status"]=="abstain"),
                proposal_on_refusal=int(case["abstain"] and entry["status"]=="hypothesis"),
                yes_and_all_cited=int(not case["abstain"] and result=="yes" and entry["cited_complete"]))
        print("FOUR_CASE", json.dumps(dict(case_id=key, verdicts=verdicts)), flush=True)
    summaries = {}
    for arm, t in totals.items():
        times = sorted(c["arms"][arm]["reader_path_ms"] for c in cases)
        diff = [int(c["arms"][arm]["diagnostic_verdict"]=="yes") -
                int(c["arms"]["bm25"]["diagnostic_verdict"]=="yes") for c in cases]
        summaries[arm] = dict(counts=dict(t), tokens_per_yes=t["tokens"]/t["yes"] if t["yes"] else None,
            p95_reader_path_ms=times[ceil(.95*len(times))-1], yes_vs_bm25=paired(diff))
    print("FOUR_RESULT", json.dumps(dict(formal_gate=False, qa_accuracy=None,
        scope="50 development questions, local rubric positives only; unresolved and missing give no credit",
        prediction_sha=prediction_sha, report_sha=report_sha, reader_usage=seal["usage"],
        physical_judge_usage=dict(usage), summaries=summaries)), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2], sys.argv[3], Path(sys.argv[4]), Path(sys.argv[5]))
