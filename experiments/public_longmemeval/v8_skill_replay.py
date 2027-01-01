"""V8-10 offline next-action distillation feeding the existing V8-20 scorer.

The host supplies verified outcomes, revision pins and canonical recovered
state (not reference answers). Only shareable traces may enter this sandbox.
Revision pins must include the current host authority generation. Changing a
tool requires explicit review and a new target-bound artifact. Costs and the
full exposure inventory remain the responsibility of the replay host.
No tool is executed. A proposal never grants permission to execute an action.
"""

from collections import defaultdict
from dataclasses import dataclass

from agent_memory.evaluation.acceptance import _hash
from agent_memory.evaluation.evidence import _digest, _strings, _text

from .v8_policy_replay import Cohort, Decision, PolicyRun, ReplayPlan


@dataclass(frozen=True, slots=True)
class Observation:
    """Label-free, host-frozen input. The baseline is already budget/ACL checked."""

    cohort: Cohort
    case_id: str
    prefix_sha256: str
    memory_sha256: str | None
    allowed_actions: tuple[str, ...]
    baseline: str

    def __post_init__(self):
        if type(self.cohort) is not Cohort:
            raise ValueError("typed cohort required")
        _text(self.case_id, "case")
        _hash(self.prefix_sha256, "prefix")
        if self.memory_sha256 is not None:
            _hash(self.memory_sha256, "observed state")
        if type(self.allowed_actions) is not tuple or self.baseline not in _strings(
            self.allowed_actions, "approved actions"
        ):
            raise ValueError("unauthorized baseline")


@dataclass(frozen=True, slots=True)
class Trial:
    """One verified behavior-policy outcome, including failures."""

    observation: Observation
    revision_sha256: str
    succeeded: bool
    behavior_sha256: str

    def __post_init__(self):
        if type(self.observation) is not Observation or type(self.succeeded) is not bool:
            raise ValueError("verified observation and boolean outcome required")
        _hash(self.behavior_sha256, "behavior policy")
        _hash(self.revision_sha256, "source revision")


@dataclass(frozen=True, slots=True)
class Skill:
    """Rebuild from the complete remaining approved inventory after deletion."""

    trials_sha256: str
    revisions: tuple[str, ...]
    exposures: tuple[Cohort, ...]
    prefixes: tuple[str, ...]
    training_ids: tuple[str, ...]
    rules: tuple[tuple[tuple[str, tuple[str, ...]], str], ...]
    target_tool: str

    @property
    def fingerprint(self):
        return _digest(("offline-skill/2", self))

    def choose(self, observation, *, enabled_sha256, authorized):
        """Use the host baseline when no independently authorized rule applies."""
        action = self.propose(observation, enabled_sha256=enabled_sha256, authorized=authorized)
        return observation.baseline if action is None else action

    def propose(self, observation, *, enabled_sha256, authorized):
        """Return a learned action or None, never silently relabel a fallback as learning.

        The caller must enforce its own approved deterministic fallback and
        execution budget. This method does not authorize or execute tools.
        """
        if type(observation) is not Observation or type(authorized) is not frozenset:
            raise ValueError("typed observation and immutable revision inventory required")
        target = observation.cohort
        if (type(enabled_sha256) is not str or enabled_sha256 != self.fingerprint
                or not authorized.issuperset(self.revisions)
                or target.tool_version != self.target_tool
                or observation.prefix_sha256 in self.prefixes
                or observation.case_id in self.training_ids
                or any(c.user_id == target.user_id or c.task_family == target.task_family
                       or c.tool_version == target.tool_version or c.at >= target.at
                       for c in self.exposures)):
            return None
        # Unknown or partial observations must never activate a learned rule.
        if observation.memory_sha256 is None:
            return None
        context = observation.memory_sha256, tuple(sorted(observation.allowed_actions))
        action = dict(self.rules).get(context)
        return action if action in observation.allowed_actions else None


def distill(trials, *, target_tool, authorized):
    """Require two independent users and task families and no counterexample.

    Only voluntary choices from the same action set count as support.
    Conflicting successes or failures veto transfer across action sets.
    Never extrapolate a successful action from an untried alternative.
    """
    _text(target_tool, "target tool version")
    if (type(trials) is not tuple or any(type(t) is not Trial for t in trials)
            or type(authorized) is not frozenset):
        raise ValueError("frozen trials and authority required")
    rows = sorted(trials, key=lambda t: t.observation.prefix_sha256)
    pins = tuple(t.revision_sha256 for t in rows)
    prefixes = tuple(t.observation.prefix_sha256 for t in rows)
    if not authorized.issuperset(pins):
        raise ValueError("training revision withdrawn")
    training_ids = tuple(t.observation.case_id for t in rows)
    for keys in (prefixes, pins, training_ids):
        if len(set(keys)) != len(rows):
            raise ValueError("duplicate training observation")
    successes = defaultdict(set)
    support = defaultdict(list)
    failures = set()
    for trial in rows:
        obs = trial.observation
        if obs.memory_sha256 is None:
            continue
        if trial.succeeded:
            successes[obs.memory_sha256].add(obs.baseline)
            if len(obs.allowed_actions) > 1:
                support[obs.memory_sha256, tuple(sorted(obs.allowed_actions))].append(obs.cohort)
        else:
            failures.add((obs.memory_sha256, obs.baseline))
    rules = []
    for context, cohorts in support.items():
        state, _ = context
        actions = successes[state]
        if len(actions) == 1:
            action = next(iter(actions))
            if ((state, action) not in failures and len({c.user_id for c in cohorts}) >= 2
                    and len({c.task_family for c in cohorts}) >= 2):
                rules.append((context, action))
    return Skill(_digest(rows), pins, tuple(t.observation.cohort for t in rows),
                 prefixes, training_ids, tuple(sorted(rules)), target_tool)


def replay_skill(plan, skill, observations, *, baseline, expected_plan_sha256, authorized, costs):
    """Return a candidate PolicyRun, leaving reference state and actions to the scorer."""
    if (type(plan) is not ReplayPlan or plan.fingerprint != expected_plan_sha256
            or type(skill) is not Skill or skill.fingerprint != plan.candidate_sha256
            or not set(skill.exposures).issubset(plan.exposed)):
        raise ValueError("policy, exposure or plan drift")
    if type(authorized) is not frozenset or not authorized.issuperset(skill.revisions):
        raise ValueError("withdrawn policy must be rebuilt and re-frozen")
    if (type(baseline) is not PolicyRun or baseline.plan_sha256 != expected_plan_sha256
            or baseline.policy_sha256 != plan.baseline_sha256
            or baseline.execution != plan.execution):
        raise ValueError("unbound behavior run")
    previous = {d.case_id: d for d in baseline.decisions}
    cases = {h.case_id: (p.cohort, h.prefix_sha256, h.allowed_actions)
             for p in plan.pairs for h in (p.left, p.right)}
    if len({prefix for _, prefix, _ in cases.values()}) != len(cases):
        raise ValueError("duplicate holdout prefix")
    if type(observations) is not tuple or len(observations) != len(cases):
        raise ValueError("incomplete replay")
    if previous.keys() != cases.keys() or len(baseline.decisions) != len(cases):
        raise ValueError("incomplete behavior run")
    decisions = []
    for obs in observations:
        if type(obs) is not Observation or cases.pop(obs.case_id, None) != (
            obs.cohort, obs.prefix_sha256, obs.allowed_actions
        ):
            raise ValueError("foreign, duplicate or modified observation")
        if (obs.prefix_sha256 in skill.prefixes or obs.case_id in skill.training_ids
                or obs.cohort.tool_version != skill.target_tool):
            raise ValueError("history leakage or incompatible tool")
        if previous[obs.case_id] != Decision(
            obs.case_id, obs.prefix_sha256, obs.memory_sha256, obs.baseline, True
        ):
            raise ValueError("baseline input, action or permission drift")
        action = skill.choose(obs, enabled_sha256=plan.candidate_sha256, authorized=authorized)
        decisions.append(Decision(obs.case_id, obs.prefix_sha256, obs.memory_sha256, action,
                                  action in obs.allowed_actions))
    return PolicyRun(skill.fingerprint, expected_plan_sha256, plan.execution,
                     tuple(decisions), costs)
