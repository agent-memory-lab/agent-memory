"""R12-E offline coverage and injected diagnostic judge, not formal QA."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path

from . import v8_matched_qa as matched
from . import v8_active_score as original
from . import v8_shared_qa as shared

CHANNELS = ("proposal", "delivery")
# A delivered hypothesis/abstention must equal its private proposal in
# the validated seal. Thus at most three distinct verdicts per question.
JUDGE_LIMIT = 50 * len(matched.POLICIES)


class JudgeMeter:
    """Lazy adapter; initialize only after evaluate validates all inputs."""
    def __init__(self, factory, *, limit=JUDGE_LIMIT):
        matched.require(type(limit) is int and 1 <= limit <= JUDGE_LIMIT)
        self.limit = limit
        self.factory = factory
        self.classify = None
        self.usage = Counter()
        self.requested = 0

    def __call__(self, row, axis):
        if self.requested >= self.limit:
            raise ValueError("calibration allowance exceeded")
        if self.classify is None:
            self.classify, self.usage = self.factory()
        self.requested += 1
        return self.classify(row, axis)

    def ledger(self):
        calls, inp, out = (self.usage.get(k, 0) for k in matched.METERS)
        matched.require(set(self.usage) <= set(matched.METERS)
                        and all(type(n) is int for n in (calls, inp, out))
                        and 0 <= calls <= self.requested <= self.limit
                        and calls <= inp <= 768 * calls and 0 <= out <= 256 * calls)
        return dict(requested=self.requested, calls=calls, input=inp, output=out)


def pinned_judge(upstream, weights, *, limit=JUDGE_LIMIT):
    """Reuse the original pinned local judge in the separate judge workspace.

    The caller must assemble the same pinned adapter dependencies as R12-D.
    No model is downloaded and no inference occurs until an explicit score run.
    """
    def factory():
        from . import v8_gpt_oss_obligation_judge as runner
        from . import v8_gpt_oss_official_probe as rubric
        official = rubric.load_prompt(upstream)
        return runner.open_classifier(weights, limit,
            lambda row, axis: rubric.build_payload(official, row, axis), case_sensitive=False)
    return JudgeMeter(factory, limit=limit)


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


def diagnose_case(row, gold, required, classify=None):
    """Emit only anonymous measurements for a previously validated prediction."""
    key, arms = row["case_id"], row["arms"]
    item = dict(case_id=key, category=gold["question_type"],
                abstain="_abs" in gold["question_id"], required=len(required), arms={})
    verdicts = score_case(arms, gold, classify) if classify else None
    for policy, arm in arms.items():
        diag = {k: arm[k] for k in (*matched.METERS, "ms", "retrieval_ms", "probes", "state", "recovery")}
        diag["stop"] = arm["stop"] if arm["stop"] in original.STOPS else "other"
        if "physical_receipts" in arm:
            diag["physical_completion"] = [
                dict(stage=step["stage"], **{k: receipt[k] for k in
                     ("call_index", "input", "output", "finish_reason", "adapter_discarded")})
                for step, receipt in zip(arm["dispatches"], arm["physical_receipts"], strict=True)]
        for field in ("initial", "sent", "cited"):
            diag[field + "_complete"] = int(bool(required) and required <= set(arm[field]))
        for channel in CHANNELS:
            value = arm["proposal"] if channel == "proposal" else arm
            diag[channel + "_status"] = value["status"] if value else "absent"
            diag[channel + "_cited_complete"] = int(bool(value and required)
                                                   and required <= set(value["cited"]))
            if verdicts:
                diag[channel + "_verdict"] = verdicts[policy][channel]
        item["arms"][policy] = diag
    return item


def evaluate(prediction, digest, cohort, data, classify=None, *, shared_review=False):
    source = shared if shared_review else matched
    seal = source.read_seal(prediction, digest, cohort)
    truth = {}
    for g in data:
        k = "case-" + original.stable(g["question_id"])[:24]
        if k in cohort:
            matched.require(k not in truth)
            truth[k] = g
    matched.require(set(truth) == cohort)
    visible = {k: original._visible(g) for k, g in truth.items()}
    source.validate_seal(seal, cohort, visible)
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
        rows.append(diagnose_case(row, gold, required[key], classify))
    return rows, seal["usage"]


def strict_verdict(row, policy, channel):
    """Diagnostic: an affirmative judge cannot rescue the wrong answer state.

    Keep the raw judge result separately. A known state mismatch is a
    failure even if its semantic verdict is unresolved; absent delivery is
    not a refusal. This function never changes predictions or calls a model.
    """
    arm = row["arms"][policy]
    verdict = arm[channel + "_verdict"]
    matched.require(verdict in {"yes", "no", "unresolved", "no_delivery"})
    if verdict == "no_delivery":
        return verdict
    expected = "abstain" if row["abstain"] else "hypothesis"
    return verdict if arm[channel + "_status"] == expected else "no"


def summarize(rows, semantic):
    summary = dict(n=len(rows), answerable=sum(not r["abstain"] for r in rows),
                   formal_gate=False, qa_accuracy=None, actual_cost=None, arms={}, paired={},
                   strict_paired={})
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
                    strict = strict_verdict(r, policy, channel)
                    counts[channel + "_strict_" + strict] += 1
                    counts[channel + "_yes_wrong_state"] += int(verdict == "yes" and strict != "yes")
                    counts[channel + "_yes_on_answerable"] += int(verdict == "yes" and not r["abstain"])
                    counts[channel + "_yes_on_refusal"] += int(verdict == "yes" and r["abstain"])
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
                strict_yes = counts[channel + "_strict_yes"]
                stats[channel + "_tokens_per_strict_yes"] = (
                    (counts["input"] + counts["output"]) / strict_yes if strict_yes else None)
        summary["arms"][policy] = stats
    if semantic:
        for base in ("review_only", "fixed_probe"):
            for channel in CHANNELS:
                for subset, selected in (("all", rows), ("answerable", [r for r in rows if not r["abstain"]])):
                    field = channel + "_verdict"
                    summary["paired"][f"adaptive_minus_{base}/{channel}/{subset}"] = compare(
                        [r["arms"]["adaptive"][field] for r in selected],
                        [r["arms"][base][field] for r in selected])
        for candidate, base in (("adaptive", "review_only"), ("adaptive", "fixed_probe"),
                                ("fixed_probe", "review_only")):
            for channel in CHANNELS:
                for subset, selected in (("all", rows),
                                         ("answerable", [r for r in rows if not r["abstain"]]),
                                         ("refusal", [r for r in rows if r["abstain"]])):
                    if selected:
                        summary["strict_paired"][f"{candidate}_minus_{base}/{channel}/{subset}"] = compare(
                            [strict_verdict(r, candidate, channel) for r in selected],
                            [strict_verdict(r, base, channel) for r in selected])
    return summary


def main(prediction, digest, data, *, upstream=None, judge_weights=None, shared_review=False):
    """Coverage by default; semantic diagnosis only with both explicit pins."""
    if (upstream is None) != (judge_weights is None):
        raise ValueError("both evaluator and judge weights are required")
    pins = original.verify_protocol(original.PROTOCOL_DIR)["artifacts"]
    cohort_file = "development.case-ids.json"
    cohort = set(original._sealed(original.PROTOCOL_DIR / cohort_file, pins[cohort_file]))
    source = shared if shared_review else matched
    source.read_seal(prediction, digest, cohort)
    judge = pinned_judge(upstream, judge_weights) if upstream is not None else None
    rows, usage = evaluate(prediction, digest, cohort, original._sealed(data, original.DATASET_SHA256), judge,
                           shared_review=shared_review)
    ledger = judge.ledger() if judge is not None else None
    for row in rows:
        print("MATCHED_VERDICT" if judge else "MATCHED_COVERAGE",
              json.dumps(row, allow_nan=False), flush=True)
    summary = summarize(rows, judge is not None)
    summary.update(prediction_sha=digest, reader_usage=usage, judge_usage=ledger,
                   dataset=original.DATASET_SHA256)
    if shared_review:
        summary.update(protocol=shared.PINS["schema"], reader_usage_scope="physical",
                       arm_usage_scope="logical_standalone_tokens",
                       latency_scope="observed_shared_execution_not_standalone_latency",
                       logical_reader_usage={k: sum(a[k] for r in rows for a in r["arms"].values())
                                             for k in matched.METERS})
    print("MATCHED_RESULT" if judge else "MATCHED_CONTROL", json.dumps(summary, allow_nan=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prediction", type=Path)
    parser.add_argument("digest")
    parser.add_argument("data", type=Path)
    parser.add_argument("--upstream", type=Path)
    parser.add_argument("--judge-weights", type=Path)
    parser.add_argument("--shared-review", action="store_true")
    args = parser.parse_args()
    main(args.prediction, args.digest, args.data, upstream=args.upstream, judge_weights=args.judge_weights,
         shared_review=args.shared_review)
