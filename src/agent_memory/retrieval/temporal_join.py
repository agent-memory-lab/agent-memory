"""Opt-in host-compiled day-precision joins over delivered research evidence.

The host supplies canonical event identities and independently verified date
witnesses. This module verifies bindings and computes calendar-day relations;
it does not perform entity resolution, extract dates from free text, certify
complete retrieval, or prove semantic entailment. Reuse the existing research
loop and its input/final guards. No storage or model transport is added.
"""

import re
from dataclasses import asdict, dataclass, replace
from datetime import date
from hashlib import sha256

from ..domain import MemoryQuery
from .evidence_research_contracts import (
    CallAllowance,
    EvidenceRecord,
    EvidenceRequirement,
    QueryContract,
    ResearchLimits,
    TemporalResolution,
    bounded_text,
    digest,
)

POLICY = "host-day-join/1"
_OPERATORS = ("elapsed_days", "day_delta", "event_order")
_MAX_WITNESSES = 32  # Existing TemporalResolution evidence-key cap.


def _sha(value, name):
    if (type(value) is not str or len(value) != 64
            or any(c not in "0123456789abcdef" for c in value)):
        raise ValueError("invalid_" + name)


def _day(value):
    if type(value) is not str or len(value) != 10:
        raise ValueError("exact_iso_calendar_day_required")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("exact_iso_calendar_day_required")
    return parsed


@dataclass(frozen=True, slots=True)
class EventDateOperand:
    """Host-verified canonical identity, not a model-authorized entity merge."""

    entity_id: str
    event_id: str
    search_text: str

    def __post_init__(self):
        bounded_text(self.entity_id, "entity_id", 128)
        bounded_text(self.event_id, "event_id", 128)
        bounded_text(self.search_text, "event_search", 2048)


def _requirements(query, first, second, operation):
    if type(query) is not MemoryQuery:
        raise ValueError("host_memory_query_required")
    if type(first) is not EventDateOperand or type(second) is not EventDateOperand:
        raise ValueError("typed_event_operands_required")
    if (first.entity_id, first.event_id) == (second.entity_id, second.event_id):
        raise ValueError("distinct_event_identities_required")
    if operation not in _OPERATORS or type(operation) is not str:
        raise ValueError("unsupported_day_join_operator")
    # Keep both endpoint retrievals independently actionable. Do not guess a
    # discriminator if the host provided identical search expressions.
    if first.search_text.strip().casefold() == second.search_text.strip().casefold():
        raise ValueError("distinct_event_searches_required")
    identity = digest((POLICY, operation, asdict(first), asdict(second)))
    return (
        EvidenceRequirement("first:" + identity, first.search_text),
        EvidenceRequirement("second:" + identity, second.search_text),
        EvidenceRequirement("join:" + identity, query.text, kind="temporal", precision="day"),
    )


@dataclass(frozen=True, slots=True)
class TemporalJoinPlan:
    contract: QueryContract
    first: EventDateOperand
    second: EventDateOperand
    operation: str

    def __post_init__(self):
        if type(self.contract) is not QueryContract:
            raise ValueError("host_query_contract_required")
        if (self.contract.registered_question is not None
                or self.contract.allow_approximate
                or self.contract.requirements != _requirements(
                    self.contract.query, self.first, self.second, self.operation)):
            raise ValueError("day_join_contract_mismatch")

    @property
    def operands(self):
        return (
            (self.contract.requirements[0].id, self.first),
            (self.contract.requirements[1].id, self.second),
        )

    @property
    def relation_id(self):
        return self.contract.requirements[2].id


def compile_day_join(query, first, second, *, operation="elapsed_days", actor="host", limits=None):
    """Compile two explicit operands + one exact temporal obligation.

    Query scope, valid_at/known_at, request identity and budgets stay unchanged.
    The relation ID binds the ordered identities, operation and policy. Natural
    language endpoint discovery/approval remains the host's responsibility.
    """
    requirements = _requirements(query, first, second, operation)
    contract = QueryContract(query, requirements, actor=actor,
                             limits=ResearchLimits() if limits is None else limits)
    return TemporalJoinPlan(contract, first, second, operation)


@dataclass(frozen=True, slots=True)
class ReviewedLocalDay:
    """Host-reviewed local calendar day for one record and its source reference.

    The host must independently establish the speaker's reference date. Neither
    the model nor the storage timestamp is an authority for this annotation.
    """

    evidence_key: str
    local_day: str
    source: str

    def __post_init__(self):
        _sha(self.evidence_key, "evidence_key")
        _day(self.local_day)
        bounded_text(self.source, "local_day_source", 256)


def _relative_day(phrase, anchor, key):
    if type(anchor) is not ReviewedLocalDay or anchor.evidence_key != key:
        raise ValueError("reviewed_local_day_required")
    bounded_text(phrase, "relative_day_phrase", 64)
    days = {"today": 0, "今天": 0, "yesterday": 1, "昨天": 1}.get(phrase.lower())
    if days is None:
        match = re.fullmatch(r"([1-9][0-9]{0,6})(?: (days?) ago| ?天前)", phrase, re.I | re.A)
        if not match:
            raise ValueError("unsupported_relative_day")
        days = int(match[1])
        if match[2] and (match[2].lower() == "day") != (days == 1):
            raise ValueError("invalid_relative_day_count")
    # Ordinal arithmetic checks the lower calendar bound without datetime rollover.
    return date.fromordinal(_day(anchor.local_day).toordinal() - days).isoformat()


def _relative_span(text, offset, phrase):
    end = offset + len(phrase)
    if text[offset:end] != phrase:
        return False
    before = text[max(0, offset - 48):offset]
    # Never bind the tail of a larger number, decimal or range.
    if phrase[0].isdigit() and re.search(r"(?:\d|\d,|[./]|[+−–-]\s*)\Z", before):
        return False
    if phrase.isascii():
        if re.search(r"\w\Z", before, re.A) or re.match(r"\w", text[end:end + 1], re.A):
            return False
        if phrase.lower() == "yesterday" and re.search(
            r"\bday\s+before\s+\Z", before, re.I
        ):
            return False
    return True


@dataclass(frozen=True, slots=True)
class DateWitness:
    """Trusted host annotation bound to an exact date span in one record.

    This binding does not itself show that the date describes the selected
    event. A trusted host must establish entity, event and valid-time semantics,
    including any contradictions in the inputs it reviewed.
    """

    contract_fingerprint: str
    requirement_id: str
    entity_id: str
    event_id: str
    evidence_key: str
    source_id: str
    source_revision: str | None
    text_sha256: str
    offset: int
    day: str
    phrase: str | None = None
    anchor: ReviewedLocalDay | None = None

    def __post_init__(self):
        for name in ("contract_fingerprint", "evidence_key", "text_sha256"):
            _sha(getattr(self, name), name)
        for name in ("requirement_id", "entity_id", "event_id", "source_id"):
            bounded_text(getattr(self, name), name, 128)
        if self.source_revision is not None:
            bounded_text(self.source_revision, "source_revision", 128)
        if type(self.offset) is not int or self.offset < 0:
            raise ValueError("invalid_date_offset")
        _day(self.day)
        if (self.phrase is None) != (self.anchor is None):
            raise ValueError("incomplete_relative_day_witness")

    @classmethod
    def bind(cls, plan, requirement_id, record, *, offset, day):
        """Host-only helper; validates identity binding again on every use."""
        if type(plan) is not TemporalJoinPlan or type(record) is not EvidenceRecord:
            raise ValueError("typed_plan_and_record_required")
        operand = dict(plan.operands).get(requirement_id)
        if operand is None:
            raise ValueError("unknown_day_join_operand")
        return cls(plan.contract.fingerprint, requirement_id, operand.entity_id,
                   operand.event_id, record.key, record.source_id,
                   record.source_revision, record.text_sha256, offset, day)

    @classmethod
    def bind_relative(cls, plan, requirement_id, record, *, offset, phrase, anchor):
        """Resolve a host-selected exact phrase, never a model-proposed date."""
        if type(record) is not EvidenceRecord or type(record.text) is not str:
            raise ValueError("typed_plan_and_record_required")
        day = _relative_day(phrase, anchor, record.key)
        bound = cls.bind(plan, requirement_id, record, offset=offset, day=day)
        if not _relative_span(record.text, offset, phrase):
            raise ValueError("relative_date_span_mismatch")
        return replace(bound, phrase=phrase, anchor=anchor)


@dataclass(frozen=True, slots=True)
class DayJoinAssessment:
    status: str
    reason: str
    resolution: TemporalResolution | None = None


def _stop(status, reason):
    return DayJoinAssessment(status, reason)


def assess_day_join(plan, contract, records, witnesses):
    """Pure, bounded validation + deterministic join over host witnesses.

    All supplied witnesses must match, not just the ones favoring an answer.
    An absent operand or conflicting dates yield no resolution. This checks the
    supplied evidence only, not the completeness of the underlying corpus.
    """
    if (type(plan) is not TemporalJoinPlan or type(contract) is not QueryContract
            or contract.fingerprint != plan.contract.fingerprint):
        return _stop("invalid", "contract_binding_mismatch")
    if (type(records) is not tuple or len(records) > contract.limits.max_evidence_items
            or any(type(r) is not EvidenceRecord or type(r.key) is not str for r in records)
            or len({r.key for r in records}) != len(records)):
        return _stop("invalid", "invalid_evidence_records")
    if (type(witnesses) is not tuple or len(witnesses) > _MAX_WITNESSES
            or any(type(w) is not DateWitness for w in witnesses)):
        return _stop("invalid", "invalid_date_witnesses")
    operands = dict(plan.operands)
    by_key = {r.key: r for r in records}
    dates = {rid: set() for rid in operands}
    local_days = {}
    keys = set()
    for w in witnesses:
        operand = operands.get(w.requirement_id)
        record = by_key.get(w.evidence_key)
        if (w.contract_fingerprint != contract.fingerprint or operand is None
                or (w.entity_id, w.event_id) != (operand.entity_id, operand.event_id)
                or record is None or w.source_id != record.source_id
                or w.source_revision != record.source_revision
                or w.text_sha256 != record.text_sha256 or type(record.text) is not str):
            return _stop("invalid", "witness_binding_mismatch")
        if sha256(record.text.encode()).hexdigest() != record.text_sha256:
            return _stop("invalid", "record_content_digest_mismatch")
        if w.phrase is not None:
            try:
                day = _relative_day(w.phrase, w.anchor, record.key)
            except ValueError:
                return _stop("invalid", "invalid_relative_day")
            if day != w.day or not _relative_span(record.text, w.offset, w.phrase):
                return _stop("invalid", "relative_date_span_mismatch")
            if local_days.setdefault(record.key, w.anchor.local_day) != w.anchor.local_day:
                return _stop("conflict", "conflicting_local_days")
        else:
            start, end = w.offset, w.offset + len(w.day)
            if (end > len(record.text) or record.text[start:end] != w.day
                    or (start and record.text[start - 1].isdigit())
                    or (end < len(record.text) and record.text[end].isdigit())):
                return _stop("invalid", "date_span_mismatch")
        dates[w.requirement_id].add(_day(w.day))
        keys.add(w.evidence_key)
    if any(len(values) > 1 for values in dates.values()):
        return _stop("conflict", "conflicting_event_days")
    if any(not values for values in dates.values()):
        return _stop("insufficient", "missing_event_day")
    a, b = (next(iter(dates[rid])) for rid, _ in plan.operands)
    delta = (b - a).days  # Calendar days, never elapsed 24-hour durations.
    if plan.operation == "elapsed_days" and delta < 0:
        return _stop("conflict", "end_before_start")
    if plan.operation == "event_order":
        value = ("first event before second" if delta > 0 else
                 "first event after second" if delta < 0 else "same calendar day")
        value += f" ({a.isoformat()}, {b.isoformat()})"
    else:
        value = f"{delta} calendar days ({a.isoformat()} to {b.isoformat()})"
    resolution = TemporalResolution(plan.relation_id, value, "day", False, tuple(sorted(keys)))
    return DayJoinAssessment("resolved", "bound_calendar_day_join", resolution)


class DayJoinResolver:
    """Existing EvidenceResearchLoop temporal_resolver adapter.

    witness_provider is a synchronous, bounded, local trusted host function of
    (plan, records). It must not call a model, fetch other records or authorize
    new data. The loop checks returned keys against reader support and the
    final guard; no independent delivery path is introduced.
    """

    def __init__(self, plan, witness_provider):
        if type(plan) is not TemporalJoinPlan or not callable(witness_provider):
            raise ValueError("typed_plan_and_host_witness_provider_required")
        self.plan = plan
        self.witness_provider = witness_provider

    async def __call__(self, contract, records, allowance):
        if (type(allowance) is not CallAllowance or allowance.max_model_calls != 0):
            raise ValueError("model_free_temporal_allowance_required")
        if (type(contract) is not QueryContract
                or contract.fingerprint != self.plan.contract.fingerprint):
            return ()
        # Refuse malformed/excessive input before invoking the host provider.
        if (type(records) is not tuple or len(records) > contract.limits.max_evidence_items
                or any(type(r) is not EvidenceRecord for r in records)):
            return ()
        result = assess_day_join(self.plan, contract, records, self.witness_provider(self.plan, records))
        return (result.resolution,) if result.resolution is not None else ()

    async def verify(self, contract, records, support, temporal, allowance):
        """Recompute a proposed relation from independently selected host witnesses.

        The combined set of evidence keys cannot distinguish exchanged operands.
        Check each binding before accepting even a numerically correct result.
        """
        if type(allowance) is not CallAllowance or allowance.max_model_calls != 0:
            raise ValueError("model_free_temporal_allowance_required")
        if (
            type(contract) is not QueryContract
            or contract.fingerprint != self.plan.contract.fingerprint
            or type(records) is not tuple
            or len(records) > contract.limits.max_evidence_items
            or any(type(r) is not EvidenceRecord for r in records)
        ):
            return False
        witnesses = self.witness_provider(self.plan, records)
        checked = assess_day_join(self.plan, contract, records, witnesses)
        if checked.status != "resolved":
            return False
        for rid, _ in self.plan.operands:
            expected = {w.evidence_key for w in witnesses if w.requirement_id == rid}
            if set(support.get(rid, ())) != expected:
                return False
        relation = self.plan.relation_id
        proposed = temporal.get(relation)
        expected = checked.resolution
        return (
            type(proposed) is TemporalResolution
            and proposed.requirement_id == relation
            and proposed.precision == expected.precision
            and proposed.approximate == expected.approximate
            and proposed.value == expected.value
            and set(proposed.evidence_keys) == set(expected.evidence_keys)
            and set(support.get(relation, ())) == set(expected.evidence_keys)
        )
