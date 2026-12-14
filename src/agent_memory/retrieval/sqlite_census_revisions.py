"""Host-observed, immutable SQLite census events and their current projection.

Only explicit observations participate. The source is identified within one
partition and event type, independently of which window the host is querying.
No private admission record is promoted and no model runs during observation.
"""

from ..operations.restore_readiness import serving_write
from .census import CensusWindow as SQLiteCensusWindow
from .census import append_revision, revision_event
from .evidence_research_contracts import bounded_text
from .sqlite_census_epochs import versions


__all__ = ["SQLiteCensusWindow", "initialize", "observe"]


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
    if not backend._census_keys:
        raise ValueError("revision_census_not_enabled")
    scope = backend.bound_scope
    identity, event = revision_event(
        scope, backend.policies.get(domain), backend._memory_limits,
        source_id=source_id, revision=revision, content=content,
        occurred_at=occurred_at, actor=actor,
    )
    async with backend.serving_access(scope), serving_write(backend.repository) as uow:
        head = await uow.run_sync(_head, backend._census_keys, identity)
        result = await append_revision(uow, event, head)
        if not result.duplicate:
            await uow.run_sync(_advance, identity, revision, event.id)
        return result
