"""Closed-census invariants shared by the native adapters. No SQL or model calls."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from ..consolidation.admission_runtime import ATOM_EVENT_TYPES
from ..domain import IngestResult, MemoryChannel, MemoryEvent, canonical_json
from .evidence_research_contracts import QueryContract, bounded_text, digest
from .fact_lookup import CORRECTION_PREFIX, is_fact_event


def _utc(value):
    if type(value) is not datetime or value.utcoffset() is None:
        raise ValueError("census_time_zone_required")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class CensusWindow:
    """Half-open interval of event occurrence instants, under current knowledge."""

    start: datetime
    end: datetime

    def __post_init__(self):
        object.__setattr__(self, "start", _utc(self.start))
        object.__setattr__(self, "end", _utc(self.end))
        if self.end <= self.start:
            raise ValueError("invalid_census_window")


@dataclass(frozen=True, slots=True)
class CensusPolicy:
    domain: str
    event_type: str
    max_rows: int = 100
    window: CensusWindow | None = None
    current_revisions: bool = False
    max_scan: int = 4096

    @property
    def restricted(self):
        return self.window is not None or self.current_revisions

    def __post_init__(self):
        bounded_text(self.domain, "census_domain", 128)
        bounded_text(self.event_type, "census_event_type", 128)
        if type(self.max_rows) is not int or not 1 <= self.max_rows <= 100:
            raise ValueError("invalid_census_max_rows")
        if self.window is not None and type(self.window) is not CensusWindow:
            raise ValueError("invalid_census_window")
        if type(self.current_revisions) is not bool:
            raise ValueError("invalid_census_revision_policy")
        if is_fact_event(self.event_type) and (
            not self.event_type.startswith(CORRECTION_PREFIX)
            or self.window is None or self.current_revisions
        ):
            raise ValueError("fact_correction_window_required")
        if type(self.max_scan) is not int or not self.max_rows <= self.max_scan <= 100_000:
            raise ValueError("invalid_census_scan_limit")


def revision_event(scope, policy, limits, *, source_id, revision, content, occurred_at, actor):
    bounded_text(source_id, "source_id", 256)
    bounded_text(actor, "actor", 128)
    bounded_text(content, "content", 32_000)
    if type(revision) is not int or not 1 <= revision < 2**63:
        raise ValueError("invalid_source_revision")
    if (policy is None or not policy.current_revisions
            or policy.event_type in ATOM_EVENT_TYPES
            or policy.event_type == "agent.memory.context"):
        raise ValueError("revision_census_not_enabled")
    identity = (scope.partition_key(), policy.event_type, digest(("census-source/1", source_id)))
    key = "census-v1:" + digest((identity, revision))
    event = MemoryEvent(
        scope, policy.event_type, content, occurred_at=_utc(occurred_at), actor=actor,
        idempotency_key=key, metadata={"census_source": identity[2], "revision": revision},
    )
    if (len(content) > limits.max_event_characters
            or len(canonical_json(event.metadata).encode()) > limits.max_metadata_bytes):
        raise ValueError("census_event_too_large")
    return identity, event


async def append_revision(uow, event, head):
    """Check ownership and replay against the locked current source head."""
    scope, actor, revision = event.scope, event.actor, event.metadata["revision"]
    if head is not None:
        prior = await uow.get_source_event(scope, head[1])
        expected = {**event.metadata, "revision": head[0]}
        if (prior is None or prior.actor != actor or prior.event_type != event.event_type
                or prior.metadata != expected):
            raise ValueError("source_owner_or_head_changed")
    previous = await uow.find_event_by_idempotency(scope, event.idempotency_key)
    if previous is not None:
        if (head is None or revision > head[0]
                or (revision == head[0] and previous.id != head[1])
                or previous.event_type != event.event_type or previous.actor != actor
                or previous.content != event.content or previous.occurred_at != event.occurred_at
                or previous.metadata != event.metadata
                or not await uow.events_exist(scope, (previous.id,))):
            raise ValueError("source_revision_conflict")
        return IngestResult(previous.id, (), (), True, ())
    if revision != (1 if head is None else head[0] + 1):
        raise ValueError("source_revision_out_of_sequence")
    await uow.append_event(event)
    return IngestResult(event.id, (), (), False, ())


@dataclass(frozen=True, slots=True)
class CensusTicket:
    store_id: str
    attempt_id: str
    result_sha256: str


def valid_ticket(ticket):
    return type(ticket) is CensusTicket and not any(
        type(value) is not str or len(value) != length
        or any(char not in "0123456789abcdef" for char in value)
        for value, length in (
            (ticket.store_id, 32), (ticket.attempt_id, 32), (ticket.result_sha256, 64),
        )
    )


def access_key(scope, actor, purpose, domain):
    bounded_text(actor, "actor", 128)
    bounded_text(purpose, "purpose", 128)
    bounded_text(domain, "domain", 128)
    return digest(("census-access/1", scope.partition_key(), actor, purpose, domain))


def delivery_context(scope, policies, contract, actor, purpose):
    if (type(contract) is not QueryContract or len(contract.requirements) != 1
            or contract.query.scope != scope
            or contract.actor != actor or contract.registered_question is not None
            or contract.identity_review_sha256 is not None
            or contract.query.known_at is not None or contract.query.valid_at is not None
            or MemoryChannel.SEMANTIC not in contract.query.channels):
        raise ValueError("invalid_delivery_contract")
    req = contract.requirements[0]
    if (req.kind not in ("enumeration", "absence") or req.allowed_routes != ("census",)
            or req.coverage_domain not in policies
            or not policies[req.coverage_domain].restricted):
        raise ValueError("restricted_census_required")
    access = access_key(scope, actor, purpose, req.coverage_domain)
    request = digest(("census-request/1", scope.partition_key(), contract.query.request_id))
    return request, access


def count_text(req, count):
    amount = "No" if req.kind == "absence" else str(count)
    return f"{amount} recorded rows in {req.coverage_domain}."


def decision(contract, store, access, generation, snapshot, evidence_keys, count):
    req = contract.requirements[0]
    if req.kind == "absence" and count:
        return None
    answer = req.id + ": " + count_text(req, count)
    binding = digest((
        "census-registration/1", store, access, generation, contract.fingerprint,
        snapshot, evidence_keys,
    ))
    return binding, digest((binding, answer)), count


def check_ttl(ttl_seconds):
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 3600:
        raise ValueError("invalid_delivery_ttl")


def prepare_attempt(store, request, resolved, row, ttl, now):
    """Return the same unexpired ticket on replay, never a replacement."""
    if resolved is None:
        raise PermissionError("census_decision_unavailable")
    binding, result, _ = resolved
    if row is not None:
        if (row["binding"] != binding or row["result_sha256"] != result
                or not row["issued_ns"] <= now < row["expires_ns"]):
            raise ValueError("delivery_request_already_used")
        return CensusTicket(store, row["attempt_id"], result), None
    attempt = uuid4().hex
    values = request, attempt, binding, result, now, now + ttl * 1_000_000_000
    return CensusTicket(store, attempt, result), values


def ticket_error(ticket, store, row, now):
    """Reject an inapplicable ticket before reading the collection."""
    if store != ticket.store_id:
        return "wrong_store"
    if (row is None or row["attempt_id"] != ticket.attempt_id
            or row["result_sha256"] != ticket.result_sha256):
        return "invalid_ticket"
    if not row["issued_ns"] <= now < row["expires_ns"]:
        return "expired"
    return None


def registration_status(row, resolved, now):
    # A decision may expire while waiting for a lock or rechecking sources.
    if not row["issued_ns"] <= now < row["expires_ns"]:
        return "expired"
    if resolved is None or resolved[:2] != (row["binding"], row["result_sha256"]):
        return "stale_decision"
    return "already_registered" if row["registered_ns"] is not None else "prepared"
