"""Score sealed LongMemEval development predictions in a separate process.

Use ROOT PREDICTION_SHA DATA [UPSTREAM_EVALUATOR]. No questions, answers,
source IDs or evidence text are logged. Source membership is not entailment.
"""
import json
import math
import random
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

from .public_retrieval import DATASET_SHA256, stable, timestamp
from .v8_candidate_depth import labelled_turn_ids
from .v8_preflight import PROTOCOL_DIR, verify_protocol

ARMS = ("bm25", "bm25_full", "active")
PINS = dict(revision="1379f25c6b505a3fc737bd7818cb09389cf807c1",
            weight_sha="cd76ec205963b3b33350093e6904d9de16c4e666fd104e1f632d25c7f15f2a13",
            template_sha="a4aee8afcf2e0711942cf848899be66016f8d14a889ff9ede07bca099c28f715",
            seed=20261225, initial_limit=640, input_limit=1024, output_limit=64)
STATES = ("sufficient", "missing", "conflict", "unknown")
STATUSES = ("hypothesis", "abstain", "invalid", "partial")
METERS = ("calls", "input", "output")
STOPS = ("answered", "abstain", "invalid", "no_new_evidence", "context_full",
         "review_invalid", "unverified_conflict", "no_evidence", "budget", "unsupported")


def _sealed(path, digest):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("frozen input digest mismatch")
    return json.loads(raw)


def _visible(raw):
    cutoff = timestamp(raw["question_date"])
    keys = set()
    for i, (date, turns) in enumerate(zip(raw["haystack_dates"], raw["haystack_sessions"], strict=True)):
        if timestamp(date) > cutoff:
            continue
        n = 0
        for turn in turns:
            if turn["role"] in ("user", "assistant"):
                keys.add(f"session-{i:04d}.t{n:04d}")
                n += 1
    return keys


def _arm(name, item, visible, required, reference):
    status, state, answer = item["status"], item["state"], item["private_answer"]
    active = name == "active"
    calls, inp, out = (item[k] for k in METERS)
    ms, probes = item["ms"], item["probes"]
    if (status not in STATUSES or state not in (STATES if active else ("baseline",))
            or type(answer) is not str or len(answer.encode()) > 8192
            or (not answer.strip() if status == "hypothesis" else bool(answer))):
        raise ValueError("invalid assessment or answer")
    if (any(type(n) is not int for n in (calls, inp, out, probes))
            or not 0 <= probes <= int(active) or not 0 <= calls <= 1 + int(active)
            or not calls <= inp <= 1024 * calls or not 0 <= out <= 64 * calls
            or (not calls and status in ("hypothesis", "abstain"))
            or type(ms) not in (float, int) or not math.isfinite(ms) or ms < 0):
        raise ValueError("invalid usage")
    steps = item["dispatches"]
    stages = ["review", "answer"] if active else ["answer"]
    if (len(steps) != calls or [d["stage"] for d in steps] != stages[:calls]
            or any(type(d[k]) is not int or not lo <= d[k] <= hi
                   for d in steps for k, lo, hi in (("input", 1, 1024), ("output", 0, 64)))
            or any(sum(d[k] for d in steps) != item[k] for k in ("input", "output"))
            or any(type(t) not in (int, float) or not 0 <= t <= ms
                   for t in [item["retrieval_ms"], *(d["ms"] for d in steps)])
            or type(item["scanned"]) is not int or item["scanned"] < 0):
        raise ValueError("invalid dispatch receipts")
    if status in ("hypothesis", "abstain") and calls != len(stages):
        raise ValueError("missing answer stage")
    sets = {}
    row = {k: item[k] for k in (*METERS, "ms", "probes", "status", "state")}
    row["dispatches"] = [{k: d[k] for k in ("stage", "input", "output", "ms")} for d in steps]
    row.update(scanned=item["scanned"], retrieval_ms=item["retrieval_ms"])
    row["stop"] = item["stop"] if item["stop"] in STOPS else "other"
    for field in ("initial", "sent", "cited"):
        ids = item[field]
        if (type(ids) is not list or any(type(k) is not str or k not in visible for k in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("unknown, future or duplicate occurrence")
        keys = sets[field] = set(ids)
        row[field + "_hits"] = len(required & keys)
        row[field + "_complete"] = int(bool(required) and required <= keys)
    anchors = item["anchors"]
    if (type(anchors) is not list or len(anchors) != len(set(anchors))
            or not set(anchors) <= sets["initial"]
            or state in ("unknown", "baseline") and anchors
            or state == "sufficient" and not anchors
            or state == "conflict" and (len(anchors) < 2 or
                status == "hypothesis" and not set(anchors) <= sets["cited"])):
        raise ValueError("invalid assessment anchors")
    row["anchors"] = len(anchors)
    if not sets["cited"] <= sets["sent"] or bool(sets["cited"]) != (status == "hypothesis"):
        raise ValueError("invalid citation binding")
    if (sets["sent"] and item["sent"][:len(item["initial"])] != item["initial"]
            or (not probes and sets["sent"] and sets["initial"] != sets["sent"])
            or (probes and state not in ("missing", "conflict"))
            or (probes and status == "hypothesis" and not sets["cited"] - sets["initial"])):
        raise ValueError("inconsistent probe evidence")
    if not calls and sets["sent"]:
        raise ValueError("undispatched evidence")
    def normalize(s):
        return " ".join(s.casefold().split())
    row["literal"] = (int(status == "hypothesis" and normalize(answer) == normalize(reference))
                      if isinstance(reference, str) else None)
    return row


def validate(predictions, cohort, data):
    if (predictions["schema"] != "v8-active-qa/1" or predictions["dataset"] != DATASET_SHA256
            or any(predictions.get(k) != v for k, v in PINS.items())
            or len(cohort) != 50 or len(predictions["rows"]) != 50):
        raise ValueError("development protocol drift")
    rows = {x["case_id"]: x["arms"] for x in predictions["rows"]}
    if set(rows) != cohort:
        raise ValueError("duplicate, missing or off-split prediction")
    # Only bring references into scope after the sealed cohort is validated.
    truth = {k: g for g in data if (k := "case-" + stable(g["question_id"])[:24]) in cohort}
    if set(truth) != cohort:
        raise ValueError("missing development labels")
    report, total = [], Counter()
    for key in sorted(cohort):
        raw, pair = truth[key], rows[key]
        abstain = "_abs" in raw["question_id"]
        required, lost = (set(), 0) if abstain else labelled_turn_ids(raw)
        if lost or (not abstain and not required) or set(pair) != set(ARMS):
            raise ValueError("invalid occurrence mapping or arm identity")
        if (pair["bm25"]["initial"] != pair["active"]["initial"]
                or pair["bm25_full"]["initial"] != pair["bm25_full"]["sent"]):
            raise ValueError("initial control drift")
        visible = _visible(raw)
        arms = {}
        for name in ARMS:
            arms[name] = _arm(name, pair[name], visible, required, None if abstain else raw["answer"])
            total.update({k: arms[name][k] for k in METERS})
        report.append(dict(case_id=key, category=raw["question_type"], abstain=abstain,
                           required=len(required), visible=len(required & visible), arms=arms))
    if (sum(r["abstain"] for r in report) != 6 or sum(r["required"] for r in report) != 79
            or total["calls"] > 200 or any(type(predictions["usage"].get(k, 0)) is not int
            or predictions["usage"].get(k, 0) != total[k] for k in METERS)):
        raise ValueError("frozen totals drift")
    return report, rows, truth


def judge(pair, gold, classify):
    verdicts, cache = {}, {}
    for name in ARMS:
        item = pair[name]
        if item["status"] not in ("hypothesis", "abstain"):
            verdicts[name] = "no_delivery"
            continue
        value = item["private_answer"] if item["status"] == "hypothesis" else "ABSTAIN"
        if value not in cache:
            try:
                yes, status = classify((gold["question_type"], gold["question"], gold["answer"],
                                        value, "_abs" in gold["question_id"], None), "official")
            except ValueError as exc:
                if str(exc) not in ("calibration allowance exceeded", "reserved control token"):
                    raise
                yes, status = None, "unresolved"
            cache[value] = ("yes" if yes else "no") if status == "valid" and type(yes) is bool else "unresolved"
        verdicts[name] = cache[value]
    return verdicts


def paired(deltas):
    n, rng = len(deltas), random.Random(20261225)
    if not n:
        return None
    samples = sorted(100 * sum(rng.choices(deltas, k=n)) / n for _ in range(20000))
    return dict(n=n, gains=deltas.count(1), losses=deltas.count(-1),
                delta_pp=100 * sum(deltas) / n, exploratory_ci95_pp=[samples[500], samples[19499]])


def summarize(report, semantic):
    answerable = [r for r in report if not r["abstain"]]
    literal = [r for r in answerable if r["arms"]["active"]["literal"] is not None]
    result = dict(formal_gate=False, qa_accuracy=None, actual_cost=None, n=len(report),
                  answerable=len(answerable), fully_visible=sum(r["required"] == r["visible"] for r in answerable),
                  literal_n=len(literal), arms={})
    for name in ARMS:
        rows = [r["arms"][name] for r in report]
        times = sorted(a["ms"] for a in rows)
        retrieval = sorted(a["retrieval_ms"] for a in rows)
        counts, stops = Counter(), Counter()
        for r, a in zip(report, rows, strict=True):
            counts.update([a["state"], a["status"]])
            stops[a["stop"]] += 1
            counts.update({k: a[k] or 0 for k in (*METERS, "probes", "scanned", "literal", "initial_complete",
                           "sent_complete", "sent_hits", "cited_complete")})
            counts.update(proposal_on_refusal=int(r["abstain"] and a["status"] == "hypothesis"),
                          abstain_on_answerable=int(not r["abstain"] and a["status"] == "abstain"))
            if semantic:
                yes = a["verdict"] == "yes"
                counts.update([a["verdict"]])
                counts.update(yes_on_answerable=int(yes and not r["abstain"]),
                              yes_on_refusal=int(yes and r["abstain"]),
                              yes_and_all_cited=int(yes and a["cited_complete"]))
        result["arms"][name] = dict(counts=dict(counts), stops=dict(stops), p50_ms=times[math.ceil(.50 * len(times))-1],
                                     p95_ms=times[math.ceil(.95 * len(times))-1],
                                     retrieval_p50_ms=retrieval[math.ceil(.50 * len(times))-1],
                                     retrieval_p95_ms=retrieval[math.ceil(.95 * len(times))-1],
                                     tokens_per_yes=(counts["input"] + counts["output"]) / counts["yes"]
                                     if semantic and counts["yes"] else None)
    for label, subset, metric in (("literal", literal, "literal"), ("sent", answerable, "sent_complete"),
                                  ("cited", answerable, "cited_complete"), ("yes", report, "verdict"),
                                  ("yes_answerable", answerable, "verdict")):
        if metric == "verdict" and not semantic:
            continue
        def measure(a):
            return int(a[metric] == "yes") if metric == "verdict" else a[metric]
        for base in ("bm25", "bm25_full"):
            comparison = result.setdefault("paired_active_minus_" + base, {})
            comparison[label] = paired([
                measure(r["arms"]["active"]) - measure(r["arms"][base]) for r in subset])
    return result


def main(root, prediction_sha, data, upstream=None):
    pins = verify_protocol(PROTOCOL_DIR)["artifacts"]
    cohort = "development.case-ids.json"
    ids = set(_sealed(PROTOCOL_DIR / cohort, pins[cohort]))
    pred = _sealed(root / "predictions.json", prediction_sha)
    report, rows, truth = validate(pred, ids, _sealed(data, DATASET_SHA256))
    usage = None
    if upstream:
        from . import v8_gpt_oss_obligation_judge as runner
        from . import v8_gpt_oss_official_probe as rubric
        official = rubric.load_prompt(upstream)
        classify, usage = runner.open_classifier(root / "gpt-oss-20b-mxfp4.gguf", 150,
            lambda row, axis: rubric.build_payload(official, row, axis), case_sensitive=False)
    for case in report:
        if upstream:
            key = case["case_id"]
            verdicts = judge(rows[key], truth[key], classify)
            for name in ARMS:
                case["arms"][name]["verdict"] = verdicts[name]
            print("ACTIVE_VERDICT", json.dumps(dict(case_id=key, verdicts=verdicts)), flush=True)
        else:
            print("ACTIVE_COVERAGE", json.dumps(case), flush=True)
    summary = summarize(report, bool(upstream))
    summary.update(prediction_sha=prediction_sha, judge_usage=usage, dataset=DATASET_SHA256)
    print("ACTIVE_RESULT" if upstream else "ACTIVE_CONTROL", json.dumps(summary, allow_nan=False), flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]) if len(sys.argv) > 4 else None)
