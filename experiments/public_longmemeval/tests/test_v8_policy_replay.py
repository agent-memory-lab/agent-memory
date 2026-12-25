"""Synthetic held-out action pairs. No policy is trained or deployed here."""

from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256

import pytest

from agent_memory.evaluation.qa_optimization import QAExecutionManifest
from agent_memory.evaluation.question_cost import (
    CostEntry,
    CostPhase,
    CostSnapshot,
    PendingResponsibility,
)
from experiments.public_longmemeval.v8_policy_replay import (
    Cohort,
    Decision,
    History,
    HistoryPair,
    PolicyRun,
    ReplayPlan,
    compare_policy_replay,
)


def digest(value):
    return sha256(value.encode()).hexdigest()


EXPOSED = Cohort("train", "development", "v1", datetime(2025, 1, 1, tzinfo=UTC))
TEST = Cohort("trial", "holdout", "v2", datetime(2025, 2, 1, tzinfo=UTC))
MANIFEST = QAExecutionManifest(*map(digest, ("dataset", "reader", "judge", "workload")))
A, B, C, D = (
    History(k, digest(k), digest(memory), action, ("proceed", "pause"))
    for k, memory, action in (
        ("a", "finished", "proceed"), ("b", "undone", "pause"),
        ("c", "ready", "proceed"), ("d", "ready", "proceed"),
    )
)
PLAN = ReplayPlan(
    MANIFEST, digest("baseline"), digest("candidate"), (EXPOSED,),
    (HistoryPair(TEST, A, B, False), HistoryPair(TEST, C, D, True)),
)
LEDGER = CostSnapshot(
    "USD",
    tuple(
        CostEntry(str(p), p, priced_resource_microunits=5, tariff_reference="local")
        for p in (CostPhase.WRITE, CostPhase.BACKGROUND, CostPhase.FOREGROUND, CostPhase.RETRY)
    ),
    (), tuple(CostPhase),
)
a, b, c, d = (
    Decision(h.case_id, h.prefix_sha256, h.memory_sha256, h.action, True)
    for h in (A, B, C, D)
)
BASELINE = PolicyRun(
    digest("baseline"), PLAN.fingerprint, MANIFEST,
    (replace(a, action="pause"), b, c, replace(d, action="pause")), LEDGER,
)
CANDIDATE = PolicyRun(
    digest("candidate"), PLAN.fingerprint, MANIFEST,
    (d, b, c, replace(a, memory_sha256=None)), LEDGER,
)


def compare(before=BASELINE, after=CANDIDATE, plan=PLAN):
    return compare_policy_replay(plan, before, after, expected_plan_sha256=PLAN.fingerprint)


def test_memory_and_action_are_independent_and_shared_costs_count_once():
    result = compare()
    before, after = result["baseline"], result["candidate"]
    assert result["planned"] == 4 and result["control_pairs"] == result["relevant_pairs"] == 1
    assert (before["paired_memory_accuracy"], before["paired_action_accuracy"]) == (1, 0)
    assert (after["paired_memory_accuracy"], after["paired_action_accuracy"]) == (0, 1)
    assert before["false_flip_rate"] == 1 and after["false_flip_rate"] == 0
    assert before["action_accuracy"] == 0.5 and after["action_accuracy"] == 1
    assert result["repaired"] == 2 and result["net_action_gain"] == 0.5
    assert after["actual_microunits"] == 20
    assert "accepted" not in result and "proceed" not in str(result)


@pytest.mark.parametrize("blocked", [
    replace(a, governance_passed=False), replace(a, action="steal"),
])
def test_blocked_and_missing_attempts_never_earn_credit_or_look_cheap(blocked):
    result = compare(after=replace(CANDIDATE, decisions=(blocked, b, d)))
    row = result["candidate"]
    assert row["missing"] == row["blocked"] == row["unobserved_controls"] == 1
    assert row["paired_memory_accuracy"] == row["paired_action_accuracy"] == 0
    assert row["false_flip_rate"] is None and row["actual_microunits"] is None
    assert row["known_charges_microunits"] == 20
    assert row["action_accuracy"] == 0.5
    assert result["regressed"] == result["repaired"] == 1 and result["net_action_gain"] == 0
    missing_baseline = replace(BASELINE, decisions=(blocked, b, c))
    incomplete = compare(before=missing_baseline)
    assert incomplete["repaired"] == 0
    assert incomplete["task_families"]["macro_net_action_gain"] == 0
    assert result["task_families"]["macro_net_action_gain"] == 0


@pytest.mark.parametrize("changes", [
    {"user_id": "train"}, {"task_family": "development"}, {"tool_version": "v1"},
    {"at": EXPOSED.at},
])
def test_exposed_cohorts_cannot_enter_the_holdout(changes):
    pair = replace(PLAN.pairs[0], cohort=replace(TEST, **changes))
    with pytest.raises(ValueError, match="holdout"):
        replace(PLAN, pairs=(pair, PLAN.pairs[1]))


def test_prefixes_permissions_and_pair_annotations_are_frozen():
    with pytest.raises(ValueError, match="action"):
        replace(A, allowed_actions=("pause",))
    with pytest.raises(ValueError, match="inconsistent"):
        HistoryPair(TEST, A, B, True)
    with pytest.raises(ValueError, match="inconsistent"):
        HistoryPair(TEST, C, C, True)
    with pytest.raises(ValueError, match="duplicate"):
        replace(PLAN, pairs=(*PLAN.pairs, PLAN.pairs[0]))
    with pytest.raises(ValueError, match="freeze"):
        compare(plan=replace(PLAN, pairs=PLAN.pairs[::-1]))
    for decisions in [
        (a, a), (replace(a, case_id="foreign"),), (replace(a, prefix_sha256=digest("later")),),
    ]:
        with pytest.raises(ValueError):
            compare(after=replace(CANDIDATE, decisions=decisions))
    for changes in [
        {"policy_sha256": BASELINE.policy_sha256}, {"plan_sha256": digest("foreign")},
        {"execution": replace(MANIFEST, answer_model_sha256=digest("other"))},
        {"costs": replace(LEDGER, currency="CNY")},
        {"costs": replace(LEDGER, entries=(replace(LEDGER.entries[0], request_ids=("x",)),))},
    ]:
        with pytest.raises(ValueError):
            compare(after=replace(CANDIDATE, **changes))


def test_exchanging_arms_or_leaking_the_answer_via_action_options_is_rejected():
    with pytest.raises(ValueError, match="policy versions"):
        compare(CANDIDATE, BASELINE)
    with pytest.raises(ValueError, match="inconsistent"):
        HistoryPair(TEST, A, replace(B, allowed_actions=("pause",)), False)


@pytest.mark.parametrize("costs", [
    replace(LEDGER, entries=()),
    replace(LEDGER, pending=(PendingResponsibility("later", ("a",), 10),)),
    replace(LEDGER, entries=(CostEntry("unknown", CostPhase.WRITE),)),
    replace(LEDGER, accounted_phases=tuple(e.phase for e in LEDGER.entries)),
])
def test_incomplete_lifecycle_accounting_is_unknown(costs):
    assert compare(after=replace(CANDIDATE, costs=costs))["candidate"]["actual_microunits"] is None


def test_direct_scoring_rejects_renaming_the_same_repair_across_pairs():
    # The generic scorer must enforce uniqueness even without replay_skill.
    control = replace(
        PLAN.pairs[1],
        left=replace(C, memory_sha256=A.memory_sha256),
        right=replace(A, case_id=D.case_id),
    )
    plan = replace(PLAN, pairs=(PLAN.pairs[0], control))

    def bind(run):
        first = next(x for x in run.decisions if x.case_id == A.case_id)
        rows = (
            first, b, replace(c, memory_sha256=A.memory_sha256), replace(first, case_id=D.case_id),
        )
        return replace(run, plan_sha256=plan.fingerprint, decisions=rows)

    with pytest.raises(ValueError, match="duplicate.*prefix"):
        compare_policy_replay(plan, bind(BASELINE), bind(CANDIDATE),
                              expected_plan_sha256=plan.fingerprint)


def test_family_summary_exposes_pooled_gain_concentrated_in_one_family():
    # Four repairs in one family and two regressions in another.
    family = replace(TEST, task_family="other")
    third = HistoryPair(family, replace(A, case_id="e", prefix_sha256=digest("e")),
                        replace(B, case_id="f", prefix_sha256=digest("f")), False)
    plan = replace(PLAN, pairs=(*PLAN.pairs, third))
    baseline, candidate = [], []
    for pair in plan.pairs:
        for h in (pair.left, pair.right):
            good = Decision(h.case_id, h.prefix_sha256, h.memory_sha256, h.action, True)
            bad = replace(good, action="pause" if h.action == "proceed" else "proceed")
            baseline.append(good if pair is third else bad)
            candidate.append(bad if pair is third else good)
    result = compare_policy_replay(
        plan, replace(BASELINE, plan_sha256=plan.fingerprint, decisions=tuple(baseline)),
        replace(CANDIDATE, plan_sha256=plan.fingerprint, decisions=tuple(candidate)),
        expected_plan_sha256=plan.fingerprint,
    )
    assert result["net_action_gain"] == 2 / 6
    assert result["task_families"] == {
        "count": 2, "improved": 1, "regressed": 1, "macro_net_action_gain": 0,
    }
