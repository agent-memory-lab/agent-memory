"""Evaluator-only oracle packet feasibility; never a blind retriever.

Only the frozen 50-case development cohort is selected. Refusal cases have no
oracle inference path; no answers, labelled coordinates or prompts are emitted.
This measures complete-template input feasibility, not QA quality.
"""
from collections import Counter
import json
from pathlib import Path
import sys
from datetime import datetime

from . import v8_active_qa as qa
from . import v8_active_score as original
from . import v8_matched_qa as matched
from . import v8_reader_diagnostic as probe

BUDGETS = (256, 512, 1024)


def coordinates(data, cohort):
    """Evaluator-only coordinates; do not persist or share with blind selection."""
    matched.require(len(cohort) == 50)
    result = {}
    for raw in data:
        key = "case-" + original.stable(raw["question_id"])[:24]
        if key not in cohort:
            continue
        matched.require(key not in result)
        if "_abs" in raw["question_id"]:
            result[key] = None
        else:
            ids, lost = original.labelled_turn_ids(raw)
            matched.require(not lost and bool(ids))
            result[key] = frozenset(ids)
    matched.require(set(result) == set(cohort)
                    and sum(v is None for v in result.values()) == 6
                    and sum(len(v) for v in result.values() if v is not None) == 79)
    return result


def measure_packet(query, pool, required, count):
    if required is None:
        return {"status": "excluded_refusal"}
    if not required:
        raise ValueError("empty oracle support")
    if not required <= pool.keys():
        return {"status": "not_visible"}
    if len(required) > 24:
        return {"status": "too_many_occurrences"}
    ordered = sorted(required, key=lambda k: (datetime.fromisoformat(pool[k].occurred_at), k))
    lengths = []
    def meter(prompt):
        n = count(prompt)
        lengths.append(n)
        return n
    packet = probe.prepare_packet(query, pool, ordered, meter)
    if packet["status"] == "not_visible":
        return {"status": "not_visible"}
    matched.require(len(lengths) == 2)
    return {"status": packet["status"], "input": dict(zip(("direct", "guided"), lengths, strict=True))}


def preflight(queries, corpus, data, count):
    matched.require(set(queries) == set(corpus))
    labels = coordinates(data, set(queries))
    states, fit = Counter(), Counter()
    for key in sorted(queries):
        q = queries[key]
        matched.require(q["case_id"] == key)
        if labels[key] is None:
            measured = {"status": "excluded_refusal"}
        else:
            measured = measure_packet(q, qa.projection(corpus[key], q["question_date"]),
                                      labels[key], count)
        states[measured["status"]] += 1
        if "input" in measured:
            for budget in BUDGETS:
                fit[budget] += int(max(measured["input"].values()) <= budget)
    matched.require(sum(states.values()) == 50 and states["excluded_refusal"] == 6
                    and states["ready"] == fit[1024])
    return {"schema": "v8-oracle-feasibility/1", "dataset": original.DATASET_SHA256,
            "n": 50, "answerable": 44, "labelled_turns": 79,
            "status": dict(states), "both_fit": {str(b): fit[b] for b in BUDGETS},
            "reader_calls": 0, "formal_gate": False, "qa_accuracy": None}


def main(prepared, weights, data):
    queries, corpus = qa.dev_inputs(prepared)
    # In a separate evaluator-only workspace; never materialize oracle packets.
    source = original._sealed(data, original.DATASET_SHA256)
    count, _, physical = qa.load_model(weights / qa.MODEL, max_calls=150)
    report = preflight(queries, corpus, source, count)
    matched.require(not any(physical.values()))
    print("ORACLE_FEASIBILITY", json.dumps(report, allow_nan=False), flush=True)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
