"""V8-20 offline policy comparison on host-frozen, paired histories.

The evaluator sees labels only after both policies have produced their traces.
A prefix digest binds the ordered visible input through the decision point.
Memory digests identify canonical task-relevant state, not generated prose.
The host attests these bindings, permissions, exposure inventory and costs.
This module neither executes actions nor authorizes policy promotion.
"""

from dataclasses import dataclass
from datetime import datetime
from math import fsum

from agent_memory.evaluation.acceptance import _hash
from agent_memory.evaluation.evidence import _digest, _strings, _text, _time
from agent_memory.evaluation.qa_optimization import QAExecutionManifest
from agent_memory.evaluation.question_cost import CostPhase, CostSnapshot


@dataclass(frozen=True, slots=True)
class Cohort:
    user_id: str
    task_family: str
    tool_version: str
    at: datetime

    def __post_init__(self):
        for field in ("user_id", "task_family", "tool_version"):
            _text(getattr(self, field), field)
        object.__setattr__(self, "at", _time(self.at, "decision time"))


@dataclass(frozen=True, slots=True)
class History:
    case_id: str
    prefix_sha256: str
    memory_sha256: str
    action: str
    allowed_actions: tuple[str, ...]

    def __post_init__(self):
        _text(self.case_id, "case_id")
        _hash(self.prefix_sha256, "prefix")
        _hash(self.memory_sha256, "memory")
        if type(self.allowed_actions) is not tuple or self.action not in _strings(
            self.allowed_actions, "allowed actions"
        ):
            raise ValueError("reference action outside the frozen action set")


@dataclass(frozen=True, slots=True)
class HistoryPair:
    cohort: Cohort
    left: History
    right: History
    control: bool

    def __post_init__(self):
        if type(self.cohort) is not Cohort or type(self.control) is not bool:
            raise ValueError("typed cohort and pair kind required")
        if type(self.left) is not History or type(self.right) is not History:
            raise ValueError("two typed histories required")
        # Both policies see the same choices. A relevant change must alter
        # both expected results. A nuisance change must preserve both.
        if (
            self.left.prefix_sha256 == self.right.prefix_sha256
            or (self.left.memory_sha256 == self.right.memory_sha256) != self.control
            or (self.left.action == self.right.action) != self.control
            or self.left.allowed_actions != self.right.allowed_actions
        ):
            raise ValueError("inconsistent paired histories")


@dataclass(frozen=True, slots=True)
class ReplayPlan:
    execution: QAExecutionManifest
    baseline_sha256: str
    candidate_sha256: str
    exposed: tuple[Cohort, ...]  # union of training and tuning for both policies
    pairs: tuple[HistoryPair, ...]

    def __post_init__(self):
        if type(self.execution) is not QAExecutionManifest:
            raise ValueError("frozen execution manifest required")
        _hash(self.baseline_sha256, "baseline policy")
        _hash(self.candidate_sha256, "candidate policy")
        if self.baseline_sha256 == self.candidate_sha256:
            raise ValueError("distinct policy versions required")
        if type(self.exposed) is not tuple or any(type(x) is not Cohort for x in self.exposed):
            raise ValueError("typed exposure inventory required")
        if (
            type(self.pairs) is not tuple
            or any(type(p) is not HistoryPair for p in self.pairs)
            or {p.control for p in self.pairs} != {False, True}
        ):
            raise ValueError("both relevant and control pairs required")
        ids = [h.case_id for p in self.pairs for h in (p.left, p.right)]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate planned case")
        for field in ("user_id", "task_family", "tool_version"):
            seen = {getattr(x, field) for x in self.exposed}
            if any(getattr(p.cohort, field) in seen for p in self.pairs):
                raise ValueError(f"holdout overlaps exposed {field}")
        if self.exposed and max(x.at for x in self.exposed) >= min(p.cohort.at for p in self.pairs):
            raise ValueError("holdout must follow exposed history")

    @property
    def fingerprint(self):
        return _digest(self)


@dataclass(frozen=True, slots=True)
class Decision:
    case_id: str
    prefix_sha256: str
    memory_sha256: str | None
    action: str
    governance_passed: bool

    def __post_init__(self):
        _text(self.case_id, "case_id")
        _hash(self.prefix_sha256, "prefix")
        if self.memory_sha256 is not None:
            _hash(self.memory_sha256, "memory")
        _text(self.action, "action")
        if type(self.governance_passed) is not bool:
            raise ValueError("explicit permission check required")


@dataclass(frozen=True, slots=True)
class PolicyRun:
    policy_sha256: str
    plan_sha256: str
    execution: QAExecutionManifest
    decisions: tuple[Decision, ...]
    costs: CostSnapshot

    def __post_init__(self):
        _hash(self.policy_sha256, "policy")
        _hash(self.plan_sha256, "plan")
        if type(self.execution) is not QAExecutionManifest or type(self.costs) is not CostSnapshot:
            raise ValueError("typed execution manifest and ledger required")
        if type(self.decisions) is not tuple or any(
            type(d) is not Decision for d in self.decisions
        ):
            raise ValueError("typed decision log required")


def _score(plan: ReplayPlan, cases: dict[str, History], run: PolicyRun):
    rows = {d.case_id: d for d in run.decisions}
    if len(rows) != len(run.decisions) or not rows.keys() <= cases.keys():
        raise ValueError("duplicate or foreign decision")
    if any(d.prefix_sha256 != cases[k].prefix_sha256 for k, d in rows.items()):
        raise ValueError("history prefix changed")
    valid = {
        k: d for k, d in rows.items()
        if d.governance_passed and d.action in cases[k].allowed_actions
    }
    actions = {k for k, d in valid.items() if d.action == cases[k].action}
    memories = {k for k, d in valid.items() if d.memory_sha256 == cases[k].memory_sha256}
    pairs = [(p.left.case_id, p.right.case_id) for p in plan.pairs if not p.control]
    controls = [(p.left.case_id, p.right.case_id) for p in plan.pairs if p.control]
    observed = [(i, j) for i, j in controls if i in valid and j in valid]
    flips = sum(valid[i].action != valid[j].action for i, j in observed)

    ledger = run.costs
    if any(k not in cases for x in (*ledger.entries, *ledger.pending) for k in x.request_ids):
        raise ValueError("foreign cost request")
    charges = [e.actual_microunits for e in ledger.entries if e.actual_microunits is not None]
    settled = (
        len(valid) == len(cases) and charges and not ledger.pending
        and set(ledger.accounted_phases) == set(CostPhase)
        and len(charges) == len(ledger.entries)
    )

    def paired_accuracy(correct):
        return sum(i in correct and j in correct for i, j in pairs) / len(pairs)

    return {
        "policy_sha256": run.policy_sha256,
        "missing": len(cases) - len(rows),
        "blocked": len(rows) - len(valid),
        "action_accuracy": len(actions) / len(cases),
        "paired_action_accuracy": paired_accuracy(actions),
        "paired_memory_accuracy": paired_accuracy(memories),
        "unobserved_controls": len(controls) - len(observed),
        "false_flips": flips,
        "false_flip_rate": flips / len(controls) if len(observed) == len(controls) else None,
        "ledger_sha256": ledger.fingerprint,
        "known_charges_microunits": sum(charges) if charges else None,
        "actual_microunits": sum(charges) if settled else None,
    }, actions, valid.keys()


def _family_gains(pairs, repaired, regressed):
    """Give each held-out task family equal weight, without exposing identifiers."""
    families = {}
    for pair in pairs:
        ids = families.setdefault(pair.cohort.task_family, set())
        ids.update((pair.left.case_id, pair.right.case_id))
    gains = [(len(ids & repaired) - len(ids & regressed)) / len(ids)
             for ids in families.values()]
    return {
        "count": len(gains),
        "improved": sum(g > 0 for g in gains),
        "regressed": sum(g < 0 for g in gains),
        "macro_net_action_gain": fsum(gains) / len(gains),
    }


def compare_policy_replay(plan, baseline, candidate, *, expected_plan_sha256):
    """Action repairs require an observed, permitted baseline mistake.

    A missing/blocked candidate loses credit even when its baseline succeeded.
    Costs are settled ledger charges across all phases, not imputed local tariffs.
    """
    if type(plan) is not ReplayPlan or plan.fingerprint != expected_plan_sha256:
        raise ValueError("plan changed after freeze")
    for run in (baseline, candidate):
        if type(run) is not PolicyRun or run.plan_sha256 != expected_plan_sha256:
            raise ValueError("unbound policy run")
        if run.execution != plan.execution:
            raise ValueError("execution differs from plan")
    if (baseline.policy_sha256, candidate.policy_sha256) != (
        plan.baseline_sha256, plan.candidate_sha256
    ):
        raise ValueError("policy versions differ from plan")
    if baseline.costs.currency != candidate.costs.currency:
        raise ValueError("incomparable currencies")
    cases = {h.case_id: h for p in plan.pairs for h in (p.left, p.right)}
    if len({h.prefix_sha256 for h in cases.values()}) != len(cases):
        raise ValueError("duplicate holdout prefix")
    before, old, eligible = _score(plan, cases, baseline)
    after, new, _ = _score(plan, cases, candidate)
    repaired, regressed = (new - old) & eligible, old - new
    controls = sum(p.control for p in plan.pairs)
    return {
        "schema": "v8-policy-replay/1", "plan_sha256": expected_plan_sha256,
        "planned": len(cases), "relevant_pairs": len(plan.pairs) - controls,
        "control_pairs": controls, "currency": baseline.costs.currency,
        "baseline": before, "candidate": after,
        "repaired": len(repaired), "regressed": len(regressed),
        "net_action_gain": (len(repaired) - len(regressed)) / len(cases),
        "task_families": _family_gains(plan.pairs, repaired, regressed),
    }
