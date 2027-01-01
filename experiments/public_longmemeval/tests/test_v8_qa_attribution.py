"""Independent scoring records exercise masking, fixed denominators and isolation."""

from dataclasses import replace

import pytest

from agent_memory.evaluation.qa_optimization import (
    QACase, QAExecutionManifest, QAObservation, QAOptimizationPlan, QAOptimizationRun,
)
from agent_memory.evaluation.question_cost import CostSnapshot
from agent_memory.evaluation.question_statistics import BootstrapProtocol
from experiments.public_longmemeval.v8_qa_attribution import TurnEvidence, attribute_qa

HASH = "a" * 64
TURNS = (("s1:v1", 0), ("s1:v1", 1))
PLAN = QAOptimizationPlan(
    tuple(QACase(str(i), "shared", "fact", i != 2) for i in range(4)),
    HASH, HASH, HASH, HASH, BootstrapProtocol(7, 200, 0.95, 2, 2),
    0.8, 0.02, 0, 1, 1.2,
)
RUN = QAOptimizationRun(
    "baseline", PLAN.fingerprint, HASH, "offline",
    tuple(QAObservation(c.case_id, "completed", True, c.answerable, c.answerable,
                        "development", 1, governance_passed=True) for c in PLAN.cases[:3]),
    CostSnapshot("CNY", (), (), ()),
    execution_manifest=QAExecutionManifest(HASH, HASH, HASH, HASH),
)


def score(run=RUN, *rows):
    return attribute_qa(PLAN, run, rows, expected_plan_sha256=PLAN.fingerprint)


def test_independent_coverage_and_support_with_missing_case_and_abstention():
    other = (("s1:v2", 0), TURNS[1])
    result = score(
        RUN, TurnEvidence("1", RUN.fingerprint, TURNS, TURNS, (), False),
        TurnEvidence("0", RUN.fingerprint, TURNS, other, TURNS, True),
    )
    assert result["planned"] == 4 and result["scored"] == 3
    assert result["supported_or_correct_abstention_per_planned"] == 2 / 4
    assert result["outcomes"] == dict(correct_supported=1, correct_unsupported=1,
                                      correct_abstention=1, missing=1)
    a, b, c, d = result["cases"]
    assert a["first_observed_gap"] == "candidate" and a["missing_turns"]["candidate"] == 1
    assert b["first_observed_gap"] == "delivery" and b["missing_turns"]["delivery"] == 2
    assert c["first_observed_gap"] is d["first_observed_gap"] is None
    assert "s1:v1" not in str(result) and "accepted" not in result


def test_coverage_unknown_never_substitutes_for_assessed_support_or_permission():
    a, b, c = RUN.observations
    denied = replace(RUN, observations=(a, replace(b, governance_passed=False),
                                        replace(c, governance_passed=None)))
    result = score(denied, TurnEvidence("1", denied.fingerprint, citation_support=True))
    assert result["outcomes"]["correct_support_unknown"] == 1
    assert result["cases"][1]["missing_turns"] == {"candidate": None, "delivery": None}
    assert result["governance_failed"] == result["governance_unknown"] == 1
    assert result["credited"] == 0 and not any(c["credited"] for c in result["cases"])
    assert result["supported_or_correct_abstention_per_planned"] == 0
    answered = replace(RUN, observations=(replace(a, answered=False), replace(c, answered=True)))
    assert score(answered)["outcomes"] == dict(false_abstention=1, should_abstain=1, missing=2)


@pytest.mark.parametrize("status", ["unjudged", "invalid", "budget_stopped", "provider_rejected"])
def test_unscored_is_not_zero_accuracy(status):
    run = replace(RUN, observations=(replace(RUN.observations[0], status=status, correct=None),))
    report = score(run, TurnEvidence("0", run.fingerprint, TURNS, None, ()))
    assert report["scored"] == 0 and report["supported_or_correct_abstention_per_planned"] is None
    assert report["outcomes"] == {status: 1, "missing": 3} and report["credited"] is None
    assert report["cases"][0]["missing_turns"] == {"candidate": None, "delivery": 2}


@pytest.mark.parametrize("bad", [1, ("s1",), (("s1", True),), (TURNS[0],) * 2])
def test_turn_coordinates_are_unique_and_exact(bad):
    with pytest.raises(ValueError):
        TurnEvidence("0", RUN.fingerprint, candidates=bad)


def test_frozen_plan_execution_and_evidence_binding():
    row = TurnEvidence("0", RUN.fingerprint, TURNS)
    for records in [(row, row), (replace(row, case_id="foreign"),),
                    (replace(row, case_id="2"),), (replace(row, run_sha256=HASH),),
                    (replace(row, case_id="3", citation_support=True),)]:
        with pytest.raises(ValueError):
            score(RUN, *records)
    for actual in (replace(RUN, execution_manifest=None),
                   replace(RUN, execution_manifest=replace(RUN.execution_manifest, judge_sha256="b" * 64)),
                   replace(RUN, observations=(replace(RUN.observations[0], answerable=False),)),
                   replace(RUN, plan_sha256=HASH)):
        with pytest.raises(ValueError):
            score(actual)
    with pytest.raises(ValueError):
        attribute_qa(PLAN, RUN, (), expected_plan_sha256=HASH)
