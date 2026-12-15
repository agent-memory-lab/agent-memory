"""Evaluator-only diagnostics after blind answers freeze. Never send to the Reader.

The host verifies full turn coverage and independent citation support. A missing
labelled turn is not a causal explanation or a verdict on answer correctness.
Use compare_qa_optimization separately for paired statistics and cost gates.
"""

from collections import Counter
from dataclasses import dataclass

from agent_memory.evaluation.qa_optimization import (
    QAExecutionManifest,
    QAOptimizationPlan,
    QAOptimizationRun,
)

# Within a case, identify an immutable source revision and its zero-based turn.
Turns = tuple[tuple[str, int], ...]


@dataclass(frozen=True, slots=True)
class TurnEvidence:
    """None means unknown. Empty observed sets represent zero complete turns.

    Required labels, if present, must be nonempty on an answerable case.
    """

    case_id: str
    run_sha256: str
    required: Turns | None = None
    candidates: Turns | None = None
    delivered: Turns | None = None
    citation_support: bool | None = None

    def __post_init__(self):
        for turns in (self.required, self.candidates, self.delivered):
            if turns is None:
                continue
            if type(turns) is not tuple or any(
                type(t) is not tuple or len(t) != 2 or type(t[0]) is not str or not t[0].strip()
                or type(t[1]) is not int or t[1] < 0 for t in turns
            ) or len(set(turns)) != len(turns):
                raise ValueError("unique source revision and turn pairs required")
        if self.citation_support is not None and type(self.citation_support) is not bool:
            raise ValueError("invalid citation support")


def _outcome(row, support):
    if row is None:
        return "missing"
    if row.status != "completed":
        return row.status
    if not row.answered:
        if row.answerable:
            return "false_abstention"
        return "correct_abstention" if row.correct else "incorrect_abstention"
    if not row.answerable:
        return "should_abstain"
    if not row.correct:
        return "incorrect_answer"
    if support is None:
        return "correct_support_unknown"
    return "correct_supported" if support else "correct_unsupported"


def attribute_qa(plan, run, evidence, *, expected_plan_sha256):
    """Check host-supplied bindings, not their authenticity. Never confer acceptance."""
    if type(plan) is not QAOptimizationPlan or plan.fingerprint != expected_plan_sha256:
        raise ValueError("plan differs from freeze")
    if type(run) is not QAOptimizationRun or run.plan_sha256 != expected_plan_sha256:
        raise ValueError("run differs from freeze")
    if run.execution_manifest != QAExecutionManifest(
        plan.dataset_sha256, plan.answer_model_sha256, plan.judge_sha256, plan.workload_sha256
    ):
        raise ValueError("missing or inconsistent execution manifest")
    cases = {c.case_id: c for c in plan.cases}
    answers = {r.case_id: r for r in run.observations}
    if any(k not in cases or r.answerable != cases[k].answerable for k, r in answers.items()):
        raise ValueError("inconsistent observations")
    bound, receipts = run.fingerprint, {}
    for item in evidence:
        if (type(item) is not TurnEvidence or item.run_sha256 != bound
                or item.case_id not in cases or item.case_id in receipts):
            raise ValueError("foreign or duplicate evidence")
        key = item.case_id
        if item.required == () or (item.required and not cases[key].answerable):
            raise ValueError("use unknown for absent turn labels")
        if item.citation_support is not None and (key not in answers or not answers[key].answered):
            raise ValueError("citation support requires an answer")
        receipts[key] = item

    rows, outcomes, scored, credits = [], Counter(), 0, 0
    for key in cases:
        row = answers.get(key)
        item = receipts.get(key, TurnEvidence(key, bound))
        outcome = _outcome(row, item.citation_support)
        outcomes[outcome] += 1
        scored += int(row is not None and row.status == "completed")
        guard = row.governance_passed if row else None
        credited = guard is True and outcome in {"correct_supported", "correct_abstention"}
        credits += int(credited)
        gaps = {}
        for stage, turns in (("candidate", item.candidates), ("delivery", item.delivered)):
            gaps[stage] = (len(set(item.required).difference(turns))
                           if item.required and turns is not None else None)
        rows.append({
            "case_id": key, "outcome": outcome, "governance_passed": guard,
            "credited": credited, "required_turns": len(item.required) if item.required else None,
            "missing_turns": gaps,
            "first_observed_gap": next((stage for stage, count in gaps.items() if count), None),
        })
    return {
        "schema": "v8-qa-attribution/1", "run_sha256": bound,
        "planned": len(cases), "scored": scored, "outcomes": dict(outcomes),
        "credited": credits if scored else None,
        "governance_failed": sum(r.governance_passed is False for r in answers.values()),
        "governance_unknown": sum(r.governance_passed is None for r in answers.values()),
        "supported_or_correct_abstention_per_planned": credits / len(cases) if scored else None,
        "diagnostic_only": True, "cases": rows,
    }
