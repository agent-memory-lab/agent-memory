"""Host-observed, immutable SQLite census events and their current projection.

Only explicit observations participate. The source is identified within one
partition and event type, independently of which window the host is querying.
No private admission record is promoted and no model runs during observation.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from ..consolidation.admission_runtime import ATOM_EVENT_TYPES
from ..domain import IngestResult, MemoryEvent, canonical_json
from .evidence_research_contracts import bounded_text, digest
from .sqlite_census_epochs import versions


def _utc(value):
    if type(value) is not datetime or value.utcoffset() is None:
        raise ValueError("census_time_zone_required")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class SQLiteCensusWindow:
    """Half-open interval of event occurrence instants, under current knowledge."""

    start: datetime
    end: datetime

    def __post_init__(self):
        object.__setattr__(self, "start", _utc(self.start))
        object.__setattr__(self, "end", _utc(self.end))
        if self.end <= self.start:
            raise ValueError("invalid_census_window")


def initialize(connection):
    connection.execute(
        "CREATE TABLE IF NOT EXISTS research_census_revisions ("
        "partition_key TEXT NOT NULL, event_type TEXT NOT NULL, source_key TEXT NOT NULL, "
        "revision INTEGER NOT NULL CHECK(revision > 0), "
        "event_id TEXT NOT NULL UNIQUE REFERENCES events(id) ON DELETE CASCADE, "
        "is_current INTEGER NOT NULL CHECK(is_current IN (0,1)), "
        "PRIMARY KEY (partition_key, event_type, source_key, revision)) WITHOUT ROWID"
    )
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS research_census_one_current "
        "ON research_census_revisions(partition_key, event_type, source_key) WHERE is_current=1"
    )


def _head(connection, keys, identity):
    if not versions(connection, keys, identity[1], revisions=True):
        raise ValueError("census_versions_unavailable")
    row = connection.execute(
        "SELECT revision, event_id FROM research_census_revisions "
        "WHERE partition_key=? AND event_type=? AND source_key=? AND is_current=1", identity,
    ).fetchone()
    return tuple(row) if row else None


def _advance(connection, identity, revision, event_id):
    # The native SQLite UoW already holds BEGIN IMMEDIATE. The event insert
    # advances the tracked partition's epoch in this very same transaction.
    if revision > 1:
        updated = connection.execute(
            "UPDATE research_census_revisions SET is_current=0 WHERE partition_key=? "
            "AND event_type=? AND source_key=? AND revision=? AND is_current=1",
            (*identity, revision - 1),
        )
        if updated.rowcount != 1:
            raise ValueError("source_revision_conflict")
    connection.execute(
        "INSERT INTO research_census_revisions "
        "(partition_key, event_type, source_key, revision, event_id, is_current) "
        "VALUES (?,?,?,?,?,1)", (*identity, revision, event_id),
    )


async def observe(backend, domain, *, source_id, revision, content, occurred_at, actor):
    """Record an already authorized, sanitized, claim-free source observation."""
    bounded_text(domain, "domain", 128)
    bounded_text(source_id, "source_id", 256)
    bounded_text(actor, "actor", 128)
    bounded_text(content, "content", 32_000)
    if type(revision) is not int or not 1 <= revision < 2**63:
        raise ValueError("invalid_source_revision")
    policy = backend.policies.get(domain)
    if (not backend._census_keys or policy is None or not policy.current_revisions
            or policy.event_type in ATOM_EVENT_TYPES or policy.event_type == "agent.memory.context"):
        raise ValueError("revision_census_not_enabled")
    scope = backend.bound_scope
    identity = (scope.partition_key(), policy.event_type, digest(("census-source/1", source_id)))
    key = "census-v1:" + digest((identity, revision))
    event = MemoryEvent(
        scope, policy.event_type, content, occurred_at=_utc(occurred_at), actor=actor,
        idempotency_key=key, metadata={"census_source": identity[2], "revision": revision},
    )
    limits = backend._memory_limits
    if (len(content) > limits.max_event_characters
            or len(canonical_json(event.metadata).encode()) > limits.max_metadata_bytes):
        raise ValueError("census_event_too_large")
    async with backend.serving_access(scope):
        async with backend.repository.unit_of_work() as uow:
            await backend._check_restore_in_uow(uow)
            head = await uow.run_sync(_head, backend._census_keys, identity)
            if head is not None:
                prior = await uow.get_source_event(scope, head[1])
                if (prior is None or prior.actor != actor or prior.event_type != policy.event_type
                        or prior.metadata != {"census_source": identity[2], "revision": head[0]}):
                    raise ValueError("source_owner_or_head_changed")
            previous = await uow.find_event_by_idempotency(scope, key)
            if previous is not None:
                if (head is None or revision > head[0]
                        or (revision == head[0] and previous.id != head[1])
                        or previous.event_type != policy.event_type or previous.actor != actor
                        or previous.content != content or previous.occurred_at != event.occurred_at
                        or previous.metadata != event.metadata
                        or not await uow.events_exist(scope, (previous.id,))):
                    raise ValueError("source_revision_conflict")
                return IngestResult(previous.id, (), (), True, ())
            if revision != (1 if head is None else head[0] + 1):
                raise ValueError("source_revision_out_of_sequence")
            await uow.append_event(event)
            await uow.run_sync(_advance, identity, revision, event.id)
            return IngestResult(event.id, (), (), False, ())
