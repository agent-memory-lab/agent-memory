"""Synthetic V8-10 transfer and withdrawal. No benchmark or production claims."""

from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256

import pytest

from agent_memory.evaluation.qa_optimization import QAExecutionManifest
from agent_memory.evaluation.question_cost import CostSnapshot
from experiments.public_longmemeval.v8_policy_replay import (
    Cohort,
    Decision,
    History,
    HistoryPair,
    PolicyRun,
    ReplayPlan,
    compare_policy_replay,
)
from experiments.public_longmemeval.v8_skill_replay import (
    Observation,
    Trial,
    distill,
    replay_skill,
)


def digest(s):
    return sha256(s.encode()).hexdigest()


ACTIONS = ("proceed", "pause")
HOLDOUT = Cohort("user-h", "release", "v2", datetime(2026, 3, 1, tzinfo=UTC))
LEDGER = CostSnapshot("USD", (), (), ())


def trial(key, action="proceed", success=True, state="verified"):
    cohort = Cohort("u"+key, "f"+key, "v1", datetime(2026, 1, 1, tzinfo=UTC))
    obs = Observation(cohort, key, digest(key), digest(state), ACTIONS, action)
    return Trial(obs, digest("rev-"+key), success, digest("behavior"))


def train(*trials):
    pins = frozenset(t.revision_sha256 for t in trials)
    return distill(trials, target_tool="v2", authorized=pins)


T1, T2 = trial("a"), trial("b")
SKILL = train(T1, T2)
PINS = frozenset(SKILL.revisions)
ROWS = tuple(
    Observation(HOLDOUT, k, digest(k), digest(state), ACTIONS, "pause")
    for k, state in zip("wxyz", ("verified", "rolled-back", "verified", "verified"), strict=True)
)


def reference(obs, action):
    return History(obs.case_id, obs.prefix_sha256, obs.memory_sha256, action, obs.allowed_actions)


W, X, Y, Z = ROWS
PLAN = ReplayPlan(
    QAExecutionManifest(*map(digest, ("dataset", "reader", "judge", "workload"))),
    digest("baseline"), SKILL.fingerprint, SKILL.exposures,
    (HistoryPair(HOLDOUT, reference(W, "proceed"), reference(X, "pause"), False),
     HistoryPair(HOLDOUT, reference(Y, "proceed"), reference(Z, "proceed"), True)),
)


def recorded(plan, rows):
    return PolicyRun(
        plan.baseline_sha256, plan.fingerprint, plan.execution,
        tuple(Decision(x.case_id, x.prefix_sha256, x.memory_sha256, x.baseline, True)
              for x in rows),
        LEDGER,
    )


def replay(plan=PLAN, rows=ROWS, baseline=None, authorized=PINS):
    return replay_skill(
        plan, SKILL, rows, baseline=baseline or recorded(plan, rows),
        authorized=authorized, expected_plan_sha256=plan.fingerprint, costs=LEDGER,
    )


def test_new_family_control_and_relevant_pair():
    result = compare_policy_replay(
        PLAN, recorded(PLAN, ROWS), replay(), expected_plan_sha256=PLAN.fingerprint
    )
    assert result["baseline"]["paired_action_accuracy"] == 0
    assert result["candidate"]["paired_action_accuracy"] == 1
    assert result["candidate"]["false_flips"] == 0
    assert result["candidate"]["actual_microunits"] is None
    assert result["repaired"] == 3 and result["net_action_gain"] == 0.75


def test_observation_is_not_filled_from_reference():
    missing = replace(W, memory_sha256=None)
    rows = (missing, X, Y, Z)
    candidate = replay(rows=rows)
    assert candidate.decisions[0].action == "pause"
    assert candidate.decisions[0].memory_sha256 is None
    with pytest.raises(ValueError, match="permission drift"):
        replay(rows=rows, baseline=recorded(PLAN, ROWS))


def test_rebuild_and_rollback():
    assert train(T2, T1) == SKILL
    assert SKILL.choose(W, enabled_sha256=None, authorized=PINS) == "pause"
    remaining = PINS - {T2.revision_sha256}
    assert SKILL.choose(W, enabled_sha256=SKILL.fingerprint, authorized=remaining) == "pause"
    with pytest.raises(ValueError, match="withdrawn"):
        replay(authorized=remaining)
    with pytest.raises(ValueError, match="withdrawn"):
        distill((T1, T2), target_tool="v2", authorized=remaining)
    rebuilt = distill((T1,), target_tool="v2", authorized=remaining)
    assert rebuilt == train(T1)
    assert rebuilt.rules == () and rebuilt.fingerprint != SKILL.fingerprint
    assert train().rules == ()


def test_conflicting_success_failed_action_and_single_user_do_not_generalize():
    assert not train(T1, T2, trial("c", "pause")).rules
    assert not train(T1, T2, trial("c", success=False)).rules
    assert train(T1, T2, trial("c", "pause", False)).rules == SKILL.rules
    same = replace(T2, observation=replace(T2.observation, cohort=T1.observation.cohort))
    assert not train(T1, same).rules
    with pytest.raises(ValueError, match="duplicate"):
        train(T1, T1)
    with pytest.raises(ValueError, match="boolean"):
        replace(T1, succeeded=1)


def test_policy_cannot_expand_host_permissions_or_transfer_to_unreviewed_tool():
    for obs in (replace(W, allowed_actions=("pause",)),
                replace(W, cohort=replace(HOLDOUT, tool_version="v3"))):
        assert SKILL.choose(obs, enabled_sha256=SKILL.fingerprint, authorized=PINS) == "pause"
    with pytest.raises(ValueError, match="unauthorized"):
        replace(W, allowed_actions=("proceed",))


def test_replay_rejects_leakage_and_case_or_action_set_drift():
    with pytest.raises(ValueError, match="exposure"):
        replay(plan=replace(PLAN, exposed=()))
    with pytest.raises(ValueError, match="duplicate"):
        replay(rows=(X, X, Y, Z), baseline=recorded(PLAN, ROWS))
    with pytest.raises(ValueError, match="modified"):
        replay(rows=(replace(W, allowed_actions=("pause",)), X, Y, Z))
    contaminated = replace(W, prefix_sha256=T1.observation.prefix_sha256)
    pair = replace(PLAN.pairs[0], left=reference(contaminated, "proceed"))
    with pytest.raises(ValueError, match="leakage"):
        replay(plan=replace(PLAN, pairs=(pair, PLAN.pairs[1])), rows=(contaminated, X, Y, Z))


@pytest.mark.parametrize("row", (
    replace(W, case_id=T1.observation.case_id),
    replace(W, prefix_sha256=T1.observation.prefix_sha256),
    replace(W, cohort=replace(HOLDOUT, user_id=T1.observation.cohort.user_id)),
    replace(W, cohort=replace(HOLDOUT, task_family=T1.observation.cohort.task_family)),
    replace(W, cohort=replace(HOLDOUT, at=T1.observation.cohort.at)),
))
def test_direct_use_rejects_unseen_split_contamination(row):
    assert SKILL.choose(row, enabled_sha256=SKILL.fingerprint, authorized=PINS) == "pause"


def test_failed_trace_and_changed_authority_also_invalidate_old_policy():
    failed = trial("c", "pause", False)
    with_failure = train(T1, T2, failed)
    assert with_failure.rules == SKILL.rules
    assert with_failure.fingerprint != SKILL.fingerprint
    assert with_failure.choose(W, enabled_sha256=with_failure.fingerprint,
                               authorized=PINS) == "pause"
    renewed = train(T1, replace(T2, revision_sha256=digest("rev-b-new-generation")))
    assert renewed.fingerprint != SKILL.fingerprint
    assert SKILL.choose(W, enabled_sha256=SKILL.fingerprint,
                        authorized=frozenset(renewed.revisions)) == "pause"
    assert renewed.choose(W, enabled_sha256=SKILL.fingerprint,
                          authorized=frozenset(renewed.revisions)) == "pause"


def test_governance_failure_cannot_be_relabelled():
    run = recorded(PLAN, ROWS)
    forbidden = replace(run.decisions[0], governance_passed=False)
    with pytest.raises(ValueError, match="permission drift"):
        replay(baseline=replace(run, decisions=(forbidden, *run.decisions[1:])))


def test_forced_success_does_not_supply_independent_preference_evidence():
    forced = replace(T2, observation=replace(T2.observation, allowed_actions=("proceed",)))
    learned = train(T1, forced)
    assert learned.choose(W, enabled_sha256=learned.fingerprint, authorized=PINS) == "pause"
    assert not learned.rules
    assert forced.revision_sha256 in learned.revisions


def test_changed_choice_set_cannot_borrow_support_from_other_tasks():
    expanded = (*ACTIONS, "escalate")
    other = replace(T2, observation=replace(T2.observation, allowed_actions=expanded))
    assert not train(T1, other).rules
    target = replace(W, allowed_actions=expanded)
    assert SKILL.choose(target, enabled_sha256=SKILL.fingerprint, authorized=PINS) == "pause"
    reordered = replace(W, allowed_actions=ACTIONS[::-1])
    assert SKILL.choose(reordered, enabled_sha256=SKILL.fingerprint, authorized=PINS) == "proceed"


def test_renamed_holdout_duplicate_must_not_inflate_repairs():
    duplicate = replace(Y, prefix_sha256=W.prefix_sha256)
    pair = replace(PLAN.pairs[1], left=reference(duplicate, "proceed"))
    with pytest.raises(ValueError, match="duplicate.*prefix"):
        replay(plan=replace(PLAN, pairs=(PLAN.pairs[0], pair)), rows=(W, X, duplicate, Z))


def test_failure_veto_crosses_choice_sets_even_for_forced_action():
    failed = trial("c", success=False)
    forced = replace(failed, observation=replace(failed.observation, allowed_actions=("proceed",)))
    assert not train(T1, T2, forced).rules


def test_unknown_state_cannot_activate_even_an_imported_rule():
    unknown = replace(W, memory_sha256=None)
    # A manually assembled/imported Skill cannot turn an unknown state into a
    # learned rule, even if its fingerprint was explicitly pinned.
    malformed = replace(SKILL, rules=(((None, tuple(sorted(ACTIONS))), "proceed"),))
    assert malformed.choose(unknown, enabled_sha256=malformed.fingerprint, authorized=PINS) == "pause"


def test_proposal_distinguishes_authorized_baseline_match_from_fallback():
    same = replace(W, baseline="proceed")
    assert SKILL.propose(same, enabled_sha256=SKILL.fingerprint, authorized=PINS) == "proceed"
    for row, enabled, pins in (
        (same, None, PINS),
        (same, SKILL.fingerprint, PINS - {T2.revision_sha256}),
        (replace(same, memory_sha256=None), SKILL.fingerprint, PINS),
        (replace(same, memory_sha256=digest("new-state")), SKILL.fingerprint, PINS),
        (replace(same, cohort=replace(HOLDOUT, task_family=T1.observation.cohort.task_family)),
         SKILL.fingerprint, PINS),
    ):
        assert SKILL.propose(row, enabled_sha256=enabled, authorized=pins) is None
        assert SKILL.choose(row, enabled_sha256=enabled, authorized=pins) == row.baseline
