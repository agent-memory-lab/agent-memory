"""Evaluator-only exact whole-turn packing ceiling for a frozen Top-8 QA run.

This is not a selector, a semantic sufficiency test, or a proof that no
source-bound excerpt could fit. Never expose the gold set or oracle witness to
retrieval, packing, or Reader inference. The caller must use the exact same
serialized prompt and actual Reader tokenizer after predictions are frozen.
"""
from collections import Counter
from itertools import combinations


def exact_turn_ceiling(pool, required, count_input, *, budget=256):
    """Enumerate all whole-turn subsets in caller-supplied serialization order.

    count_input(tuple_of_ids) returns the actual complete prompt token count,
    or None for a subset rejected by the original renderer. No token-additivity
    or monotonicity assumption is made. Only anonymous counts leave the oracle.
    """
    if type(budget) is not int or budget < 1:
        raise ValueError("invalid input budget")
    if type(pool) is not tuple or len(pool) > 8:
        raise ValueError("expected frozen Top-8 pool")
    if any(type(k) is not str or not k for k in pool) or len(set(pool)) != len(pool):
        raise ValueError("invalid candidate identities")
    if type(required) is not frozenset or not required or any(
        type(k) is not str or not k for k in required
    ):
        raise ValueError("expected nonempty frozen evaluator label set")
    available = required.intersection(pool)
    best = None
    max_hits = None
    evaluated = invalid = fits = full_renderable = 0
    for size in range(len(pool) + 1):
        for subset in combinations(pool, size):
            evaluated += 1
            hits = len(required.intersection(subset))
            tokens = count_input(subset)
            if tokens is None:
                invalid += 1
                continue
            if type(tokens) is not int or tokens < 1:
                raise ValueError("invalid exact token count")
            if hits == len(required):
                full_renderable += 1
                best = tokens if best is None else min(best, tokens)
            if tokens <= budget:
                fits += 1
                max_hits = hits if max_hits is None else max(max_hits, hits)
    if len(available) < len(required):
        status = "candidate_missing"
    elif best is None:
        status = "no_renderable_full_turn_set"
    elif best > budget:
        status = "whole_turn_sets_over_budget"
    else:
        status = "whole_turn_set_feasible"
    return dict(status=status, required=len(required), available=len(available),
                min_full_input_tokens=best, max_full_turn_hits=max_hits,
                evaluated_subsets=evaluated, unrenderable_subsets=invalid,
                fitting_subsets=fits, renderable_full_turn_sets=full_renderable)


def classify_delivery(ceiling, *, full_complete, reader_called):
    """Separate an observed delivery from a counterfactual whole-turn ceiling."""
    if type(full_complete) is not bool or type(reader_called) is not bool:
        raise ValueError("expected exact boolean observations")
    if full_complete:
        if not reader_called or ceiling["status"] == "candidate_missing":
            raise ValueError("impossible full delivery")
        return "observed_full_delivery"
    if ceiling["status"] == "whole_turn_set_feasible":
        return "feasible_but_incomplete" if reader_called else "feasible_but_not_sent"
    return ceiling["status"]


def audit_frozen(prepared, candidates, candidate_digest, predictions,
                 prediction_digest, data, model_dir):
    """Optional adapter for the pinned native causal QA research path.

    Invoke inside its isolated scoring checkout, after freezing predictions.
    Requires its original score/validate/packet renderer and pinned tokenizer.
    Does not generate answers or change the experiment. No witness is emitted.
    """
    import json
    from . import v8_native_e5_causal_qa as qa
    from .v8_reader_delivery import turns

    report = qa.score(prepared, candidates, candidate_digest,
                      predictions, prediction_digest, data)
    artifact, cases = qa.validate_retrieval(prepared, candidates, candidate_digest)
    count, _, usage = qa.load_reader(model_dir)
    observed = {r["case_id"]: r for r in report["cases"]}
    if len(observed) != 50:
        raise ValueError("development cohort drift")
    labels = {}
    for raw in json.loads(data.read_text()):
        key = "case-" + qa.stable(raw["question_id"])[:24]
        if key in observed:
            labels[key] = qa.labelled_turn_ids(raw)
    if set(labels) != set(observed):
        raise ValueError("label cohort drift")
    counts = {arm: Counter() for arm in qa.ARMS if arm != "no_memory"}
    rows = []
    for (query, record), candidate in zip(cases, artifact["rows"], strict=True):
        key = query["case_id"]
        row = observed[key]
        required, unusable = labels[key]
        source = turns(record)
        result = {}
        for arm, totals in counts.items():
            measured = row["arms"][arm]
            if row["abstain"]:
                outcome = "abstention_case"
                result[arm] = {"outcome": outcome}
            elif unusable or not required or not set(required) <= set(source):
                outcome = "unavailable_history_or_unusable_label"
                result[arm] = {"outcome": outcome}
            else:
                ids = candidate["arms"][str(qa.DEPTH)][arm]
                if len(ids) != len(set(ids)) or not set(ids) <= set(source):
                    raise ValueError("frozen pool drift")
                ordered = tuple(sorted(ids, key=lambda k: (source[k].occurred_at, k)))
                def measure(subset):
                    spans = [(k, 0, len(source[k].text)) for k in subset]
                    try:
                        prompt = qa.packet_text(query["question"], query["question_date"],
                                                spans, source)
                    except ValueError as exc:
                        if str(exc) != "reserved control token in prompt":
                            raise
                        return None
                    return count(prompt)
                ceiling = exact_turn_ceiling(ordered, frozenset(required), measure,
                                             budget=qa.INPUT)
                outcome = classify_delivery(ceiling,
                    full_complete=bool(measured["full_complete"]),
                    reader_called=bool(measured["calls"]))
                result[arm] = dict(ceiling, outcome=outcome)
            totals[outcome] += 1
        rows.append(dict(case_id=key, category=row["category"], arms=result))
    if any(usage.values()) or len(rows) != 50:
        raise ValueError("oracle must not generate or change the cohort")
    return dict(schema="v8-exact-turn-feasibility/1", scope="development only",
                candidate_sha256=candidate_digest, prediction_sha256=prediction_digest,
                reader_revision=qa.READER_REV, packer_sha=qa.PACKER_SHA,
                budget=qa.INPUT, model_calls=0, qa_semantic_accuracy=None,
                outcomes={arm: dict(c) for arm, c in counts.items()}, cases=rows)
