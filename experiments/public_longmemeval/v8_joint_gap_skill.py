"""Offline SQLite experiment for complementary, host-approved form fields.

A single additional hit may have to fill multiple gaps. Learn which fields
arrive *together*, using observed gains from paired searches on frozen
snapshots. Success here means visible, consistent assignments only. No claim
about unseen conflicts, semantic correctness or model tokenization. The host
owns consent, the full snapshot/authority revision and withdrawal inventory.
"""

from dataclasses import dataclass, replace
from itertools import combinations
from json import dumps

from agent_memory.domain import MemoryKind, MemoryQuery
from agent_memory.evaluation.acceptance import _hash
from agent_memory.evaluation.evidence import _digest
from agent_memory.retrieval.evidence import complete_source_metadata_matches
from agent_memory.retrieval.evidence_research import (
    EvidenceGap,
    EvidenceRequirement,
    EvidenceResearchLoop,
    EvidenceUse,
    QueryContract,
    ReaderAssessment,
    ResearchLimits,
    evidence_records,
)
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.lossless_packing import LosslessBudget

from .v8_policy_replay import Cohort
from .v8_skill_replay import Observation, Skill

FIELDS = ("day", "owner", "place")
SOURCES = ("archive", "journal", "registry")
ACTIONS = (*SOURCES, "joint", "literal")
TRAIN = "sqlite/retrieve"
TARGET = "sqlite/retrieve_for_contract/forms-v1/utf8"
INITIAL = "briefing"


def _state(domain, gaps):
    return _digest(("forms/1", domain, gaps))


def _gaps(records, family):
    """Strict, controlled data format. A conflict is never positive feedback."""
    found = {}
    for record in records:
        source, task, *fields = record.text.split()
        if (
            task != family
            or source not in (*SOURCES, INITIAL)
            or len(fields) != len(FIELDS)
            or record.text.splitlines() != [record.text]
        ):
            raise ValueError("expected one complete form")
        for key, field in zip(FIELDS, fields, strict=True):
            name, sep, value = field.partition("=")
            if name != key or not sep or not value.isalpha():
                raise ValueError("invalid form field")
            if value != "pending" and found.setdefault(key, value) != value:
                raise ValueError("conflicting form fields")
    return tuple(f for f in FIELDS if f not in found)


def _measure(state, items):
    if state:
        raise ValueError("unexpected state")
    return len(dumps([(i.id, i.text) for i in items], separators=(",", ":")).encode())


class _Backend(SQLiteResearchBackend):
    async def search(self, contract, requirement, route, allowance):
        batch = await super().search(contract, requirement, route, allowance)
        bundle = batch.bundle
        items = bundle.relevant_memories
        if (
            batch.partial_reason
            or bundle.current_state
            or bundle.episodes
            or bundle.procedures
            or len(items) > 1
            or any(
                i.kind != MemoryKind.EVENT or not complete_source_metadata_matches(i) for i in items
            )
        ):
            raise ValueError("incomplete SQLite trial")
        if self.reader_budget is not None and (
            bundle.retrieval_metadata.get("packing_final_delivery_recounted") is not True
            or bundle.token_estimate != _measure((), items)
            or bundle.token_estimate > contract.query.token_budget
        ):
            raise ValueError("incorrect reader budget")
        self.bundles.append(bundle)
        return batch


@dataclass(frozen=True, slots=True)
class Arm:
    action: str
    gained: tuple[str, ...]
    searches: int
    calls: int  # includes any separate audit
    evidence_bytes: int


@dataclass(frozen=True, slots=True)
class Panel:
    observation: Observation
    revision: str | None
    domain: str
    gaps: tuple[str, ...]
    arms: tuple[Arm, ...]

    def outcome(self, action):
        return next(a for a in self.arms if a.action == action)


async def capture(memory, cohort, case_id, *, revision=None, decide=None):
    """Freeze any decisions on the first guarded read, before any follow-up.

    Every arm pays for its own initial search. The literal query depends on
    the gaps, so its outcomes never train rules on *different* queries.
    """
    scope = memory.scope
    if (
        type(cohort) is not Cohort
        or scope.user_id != cohort.user_id
        or cohort.tool_version not in (TRAIN, TARGET)
    ):
        raise ValueError("wrong cohort")
    if revision is not None:
        _hash(revision, "approved training revision")
        if cohort.tool_version != TRAIN:
            raise ValueError("transfer cannot train")
    domain = _digest((scope.tenant_id, scope.agent_id, scope.workspace_id, scope.namespace))
    budget = None if cohort.tool_version == TRAIN else LosslessBudget(_measure, "forms/1")
    first = None
    gaps = ()
    arms = []
    queries = {**{s: s for s in SOURCES}, "joint": " ".join(SOURCES)}
    for action in ACTIONS:
        seen = False
        contract = QueryContract(
            MemoryQuery(scope, INITIAL, limit=1, token_budget=256, include_current_state=False),
            (EvidenceRequirement("form", queries[action]),),
            limits=ResearchLimits(
                max_calls=7,
                max_rounds=2,
                max_model_calls=0,
                max_evidence_items=2,
                max_elapsed_ms=20000,
            ),
        )
        backend = _Backend.from_memory(memory, reader_budget=budget)
        backend.bundles = []

        async def read(c, records, allowance):
            nonlocal first, gaps, seen
            missing = _gaps(records, cohort.task_family)
            if not seen:
                seen = True
                if (
                    not missing
                    or len(records) != 1
                    or not records[0].text.startswith(INITIAL + " ")
                ):
                    raise ValueError("need an incomplete briefing")
                prefix = _digest(("briefing/1", scope, records))
                obs = Observation(
                    cohort, case_id, prefix, _state(domain, missing), ACTIONS, "joint"
                )
                if first is None:
                    first, gaps = obs, missing
                    queries["literal"] = " ".join(missing)
                    if decide is not None:
                        decide(obs)
                elif first != obs:
                    raise ValueError("changed prefix")
            if missing:
                return ReaderAssessment(gaps=(EvidenceGap("form"),))
            return ReaderAssessment(
                "covered", (EvidenceUse("form", tuple(r.key for r in records)),)
            )

        result = await EvidenceResearchLoop(backend, read, reader_model_calls=0).answer(contract)
        bundles = tuple(backend.bundles)
        if not seen or len(bundles) != 2 or result.model_calls:
            raise ValueError("incomplete trial: " + result.reason)
        records = evidence_records(bundles)
        audit = result.status != "answered"
        if audit:
            if result.reason not in ("no_new_evidence", "round_budget_exhausted"):
                raise ValueError("failed trial: " + result.reason)
            checked = await backend.finalize(contract, bundles, (), None)
            if checked is None or evidence_records(checked.bundles) != records:
                raise ValueError("stale negative trial")
        elif result.evidence != records:
            raise ValueError("stale positive trial")
        missing = _gaps(records, cohort.task_family)
        if bool(missing) != audit:
            raise ValueError("invalid outcome")
        gained = tuple(f for f in gaps if f not in missing)
        arms.append(
            Arm(
                action,
                gained,
                len(bundles),
                result.calls + audit,
                sum(_measure((), b.relevant_memories) for b in bundles),
            )
        )
    return Panel(first, revision, domain, gaps, tuple(arms))


def _checked(panels, authorized):
    if (
        type(panels) is not tuple
        or not panels
        or any(type(p) is not Panel for p in panels)
        or type(authorized) is not frozenset
    ):
        raise ValueError("approved frozen panels required")
    rows = sorted(panels, key=lambda p: p.observation.case_id)
    domain = rows[0].domain
    for p in rows:
        obs = p.observation
        _hash(p.revision, "approved revision")
        if (
            p.revision not in authorized
            or p.domain != domain
            or obs.cohort.tool_version != TRAIN
            or obs.allowed_actions != ACTIONS
            or obs.baseline != "joint"
            or obs.memory_sha256 != _state(domain, p.gaps)
            or not p.gaps
            or p.gaps != tuple(f for f in FIELDS if f in p.gaps)
            or type(p.arms) is not tuple
            or any(type(a) is not Arm for a in p.arms)
            or tuple(a.action for a in p.arms) != ACTIONS
            or any(
                a.searches != 2
                or a.calls not in (5, 7)
                or a.evidence_bytes <= 0
                or a.gained != tuple(f for f in p.gaps if f in a.gained)
                for a in p.arms
            )
        ):
            raise ValueError("unauthorized or incomplete panel")
    revisions = tuple(p.revision for p in rows)
    prefixes = tuple(p.observation.prefix_sha256 for p in rows)
    ids = tuple(p.observation.case_id for p in rows)
    if any(len(set(keys)) != len(rows) for keys in (revisions, prefixes, ids)):
        raise ValueError("duplicate panel")
    return rows, domain, revisions, prefixes, ids


def fit(panels, *, authorized, marginal=False):
    """Project joint retrieval observations onto subsets of prior gaps.

    Compare with the same-data policy maximizing expected number of fields
    retrieved. Ties, unseen states and unsupported gains keep the joint query.
    """
    if type(marginal) is not bool:
        raise ValueError("invalid comparator")
    rows, domain, revisions, prefixes, ids = _checked(panels, authorized)
    rules = []
    for size in range(1, len(FIELDS) + 1):
        for gaps in combinations(FIELDS, size):
            eligible = [p for p in rows if set(gaps) <= set(p.gaps)]
            scores = {}
            supported = set()
            for action in ACTIONS:
                if action == "literal" and any(p.gaps != gaps for p in eligible):
                    continue
                support = []
                scores[action] = 0
                for p in eligible:
                    hit = len(set(gaps).intersection(p.outcome(action).gained))
                    value = hit if marginal else int(hit == size)
                    scores[action] += value
                    if value:
                        support.append(p.observation.cohort)
                if (
                    len({c.user_id for c in support}) >= 2
                    and len({c.task_family for c in support}) >= 2
                ):
                    supported.add(action)
            best = max(scores, key=scores.get)
            if (
                best in supported
                and best != "joint"
                and list(scores.values()).count(scores[best]) == 1
            ):
                rules.append(((_state(domain, gaps), tuple(sorted(ACTIONS))), best))
    return Skill(
        _digest(("join/1", marginal, rows)),
        revisions,
        tuple(p.observation.cohort for p in rows),
        prefixes,
        ids,
        tuple(rules),
        TARGET,
    )


def preflight(training, recent, *, authorized):
    """Veto transfer on recent native regressions *before* target replay.

    Native preflight cohorts are additional exposures and costs, never target
    observations. Keep only previously proposed actions that remained useful
    when the query, slot distribution or source contents changed. This cannot
    protect against a reversal that occurs after preflight.
    """
    skill = fit(training, authorized=authorized)
    rows, domain, revisions, prefixes, ids = _checked(recent, authorized)
    exposures = tuple(p.observation.cohort for p in rows)
    if (
        domain != training[0].domain
        or set(revisions).intersection(skill.revisions)
        or set(prefixes).intersection(skill.prefixes)
        or set(ids).intersection(skill.training_ids)
        or any(
            a.user_id == b.user_id or a.task_family == b.task_family or a.at >= b.at
            for a in skill.exposures
            for b in exposures
        )
    ):
        raise ValueError("preflight cohort overlap")
    rules = []
    for context, action in skill.rules:
        matching = [p for p in rows if context[0] == p.observation.memory_sha256]
        if matching and all(p.outcome(action).gained == p.gaps for p in matching):
            rules.append((context, action))
    return Skill(
        _digest(("preflight/1", skill.fingerprint, rows)),
        skill.revisions + revisions,
        skill.exposures + exposures,
        skill.prefixes + prefixes,
        skill.training_ids + ids,
        tuple(rules),
        TARGET,
    )


def exact_history(training, *, authorized, recent=()):
    """Direct frequency control with the same observations and authority checks.

    Includes single observations. No generalization across gaps. Prefer the
    first host-approved source on tied positive counts, else the baseline.
    """
    base = (
        preflight(training, recent, authorized=authorized)
        if recent
        else fit(training, authorized=authorized)
    )
    panels = training + recent
    rules = []
    for state in sorted({p.observation.memory_sha256 for p in panels}):
        matching = [p for p in panels if p.observation.memory_sha256 == state]
        hits = {a: sum(p.outcome(a).gained == p.gaps for p in matching) for a in ACTIONS}
        best = max(ACTIONS, key=hits.get)
        if hits[best]:
            rules.append(((state, tuple(sorted(ACTIONS))), best))
    return replace(base, rules=tuple(rules), trials_sha256=_digest(("exact/1", base.trials_sha256)))
