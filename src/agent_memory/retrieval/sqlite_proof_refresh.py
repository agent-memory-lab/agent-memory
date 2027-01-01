"""Opt-in, file-backed source change detection for native open questions.

Independent native events use the same partition keys as scoped lexical
retrieval. Moves, shared dependencies and non-event changes stay database-wide.
Deliberately exclude retrieval telemetry, decision journals and
model accounting: those writes must not schedule another read. Changes outside
the watched tables (including time, external policy and restores) require host
invalidation. No background task, cached answers or cross-process publication.
"""
import asyncio
import sqlite3
from contextlib import closing

from .evidence_proof import ProvenResearchResult
from .evidence_research import EvidenceResearchLoop, _TemporalSupportReplay
from .evidence_research_adapters import SQLiteResearchBackend
from .fact_lookup import visible_partitions
from .proof_refresh import OpenProofRefresh


_TABLES = (
    "events", "claims", "claim_sources", "claim_versions", "claim_observations",
    "admission_records", "admission_versions", "admission_tombstones",
    "memory_tombstones", "state_deltas", "artifacts", "retention_purges",
)
_TRIGGERS = {}
for _table in _TABLES:
    for _op in ("INSERT", "UPDATE", "DELETE"):
        _name = f"open_proof_watch_{_table}_{_op}"
        _TRIGGERS[_name] = (
            f"CREATE TRIGGER {_name} AFTER {_op} ON {_table} BEGIN "
            "UPDATE open_proof_epoch SET revision=hex(randomblob(16)) WHERE id=1; END"
        )


# Keep the exact full-database definitions for upgrades inside the write
# transaction. Unknown trigger definitions must never be silently rewritten.
_LEGACY_EVENTS = {k: v for k, v in _TRIGGERS.items() if k.startswith("open_proof_watch_events_")}
_APPEND = "open_proof_watch_events_INSERT"
_TRIGGERS[_APPEND] = (
    f"CREATE TRIGGER {_APPEND} AFTER INSERT ON events BEGIN "
    "UPDATE open_proof_ranges SET revision=hex(randomblob(16)) "
    "WHERE partition_key=NEW.partition_key; END"
)
_COLLISION = "open_proof_watch_append_fallback"
_TRIGGERS[_COLLISION] = (
    f"CREATE TRIGGER {_COLLISION} BEFORE INSERT ON events WHEN "
    "typeof(NEW.partition_key)!='text' OR length(NEW.partition_key)!=64 "
    "OR NEW.partition_key GLOB '*[^a-f0-9]*' "
    "OR EXISTS(SELECT 1 FROM events WHERE id=NEW.id OR rowid=NEW.rowid) BEGIN "
    "UPDATE open_proof_epoch SET revision=hex(randomblob(16)) WHERE id=1; END"
)


# An event backing another projection may have consumers outside its own
# partition. Moves and changes to unique keys can also silently displace a
# different source via UPDATE OR REPLACE, so fence those globally.
_GLOBAL_OLD = (
    "typeof(OLD.partition_key)!='text' OR length(OLD.partition_key)!=64 "
    "OR OLD.partition_key GLOB '*[^a-f0-9]*' "
    "OR EXISTS(SELECT 1 FROM claim_sources WHERE event_id=OLD.id) "
    "OR EXISTS(SELECT 1 FROM admission_records WHERE event_id=OLD.id)"
    " OR EXISTS(SELECT 1 FROM admission_source_refs WHERE source_id=OLD.id)"
)
_MOVED = " OR ".join(f"OLD.{col} IS NOT NEW.{col}" for col in (
    "id", "rowid", "idempotency_key", "partition_key", "tenant_id", "namespace",
    "user_id", "agent_id", "workspace_id", "session_id",
))
for _op, _fallback in (("DELETE", _GLOBAL_OLD), ("UPDATE", f"{_GLOBAL_OLD} OR {_MOVED}")):
    _name = f"open_proof_watch_events_{_op}"
    _TRIGGERS[_name] = (
        f"CREATE TRIGGER {_name} AFTER {_op} ON events BEGIN "
        "UPDATE open_proof_ranges SET revision=hex(randomblob(16)) "
        "WHERE partition_key=OLD.partition_key; "
        "UPDATE open_proof_epoch SET revision=hex(randomblob(16)) "
        f"WHERE id=1 AND ({_fallback}); END"
    )


def _installed(db):
    return dict(db.execute(
        "SELECT name,sql FROM sqlite_master WHERE type='trigger' AND name GLOB 'open_proof_watch_*'"
    ))


def _install(repository, keys):
    with repository._connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS open_proof_epoch "
                   "(id INTEGER PRIMARY KEY CHECK(id=1), revision TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS open_proof_ranges "
                   "(partition_key TEXT PRIMARY KEY, revision TEXT NOT NULL) WITHOUT ROWID")
        db.executemany(
            "INSERT OR IGNORE INTO open_proof_ranges VALUES(?,hex(randomblob(16)))",
            ((key,) for key in keys),
        )
        installed = _installed(db)
        for name, legacy in _LEGACY_EVENTS.items():
            if installed.get(name) == legacy:
                db.execute(f"DROP TRIGGER {name}")
                del installed[name]
        if any(_TRIGGERS.get(k) != v for k, v in installed.items()):
            raise ValueError("proof_trigger_mismatch")
        if installed != _TRIGGERS:
            for name, statement in _TRIGGERS.items():
                if name not in installed:
                    db.execute(statement)
            # Reinstallation cannot attest to writes during the gap.
            db.execute("REPLACE INTO open_proof_epoch VALUES(1,hex(randomblob(16)))")


def _revision(repository, keys):
    # One fresh snapshot per boundary, no SQLite lock held across callbacks.
    with closing(repository._connect()) as db:
        db.execute("PRAGMA busy_timeout=0")
        db.execute("BEGIN")
        if _installed(db) != _TRIGGERS:
            raise ValueError("proof_trigger_unavailable")
        row = db.execute("SELECT revision FROM open_proof_epoch WHERE id=1").fetchone()
        if row is None or type(row[0]) is not str or len(row[0]) != 32:
            raise ValueError("proof_revision_unavailable")
        marks = ",".join("?" for _ in keys)
        rows = db.execute(
            f"SELECT partition_key,revision FROM open_proof_ranges WHERE partition_key IN ({marks}) "
            "ORDER BY partition_key", keys,
        ).fetchall()
        if (tuple(r[0] for r in rows) != keys
                or any(type(r[1]) is not str or len(r[1]) != 32 for r in rows)):
            raise ValueError("proof_range_unavailable")
        return row[0], tuple(r[1] for r in rows)


class _RevisionFence(asyncio.Event):
    """Sample before each budgeted callback and once after the final await."""

    def __init__(self, repository, keys, expected):
        super().__init__()
        self.repository = repository
        self.expected = expected
        self.keys = keys

    def is_set(self):
        if not super().is_set():
            try:
                if _revision(self.repository, self.keys) != self.expected:
                    self.set()
            except (sqlite3.Error, ValueError):
                self.set()
        return super().is_set()


class SQLiteProofWatch:
    """One bounded wait, at most one execution. None never authorizes reuse."""

    def __init__(self, loop, contract, *, reuse_temporal_support=False):
        if type(reuse_temporal_support) is not bool:
            raise ValueError("invalid_temporal_support_policy")
        self._reuse_temporal_support = reuse_temporal_support
        self._support = None
        if (type(loop) is not EvidenceResearchLoop
                or type(loop.backend) is not SQLiteResearchBackend
                or getattr(loop.backend, "bound_scope", None) != contract.query.scope
                or loop.proof_context_sha256 is None or loop.requirement_graph is None
                or loop.identity_reader is not None or contract.identity_review_sha256 is not None
                or any(r.allowed_routes != ("native",) for r in contract.requirements)):
            raise ValueError("native_bound_proof_required")
        loop.requirement_graph.validate_contract(contract)
        self._loop, self._contract = loop, contract
        self._repository = loop.backend.repository
        self._keys = tuple(sorted(visible_partitions(contract.query.scope)))
        self._refresh = OpenProofRefresh(contract)
        self._last = None
        self._running = False

    @classmethod
    async def open(cls, loop, contract, *, reuse_temporal_support=False):
        """Opt in only for pure readers determined by the contract and ordered records.

        Retain support keys for one successful first wave. External changes to
        reader policy, permissions, time or restores require invalidate().
        Neither a hit nor a miss certifies completeness outside native recall.
        """
        watch = cls(loop, contract, reuse_temporal_support=reuse_temporal_support)
        await asyncio.to_thread(_install, watch._repository, watch._keys)
        return watch

    def invalidate(self):
        self._support = None
        self._refresh.invalidate()
        self._last = None

    async def next_change(self, *, polls=1):
        """Initial execution or wait up to 20 probes at 50 ms intervals.

        Concurrent writes fence this execution; the new revision is eligible
        on the next call. Never retry or reset the query budget inside a call.
        """
        if type(polls) is not int or not 1 <= polls <= 20:
            raise ValueError("invalid_poll_budget")
        if self._running:
            raise RuntimeError("proof_watch_in_progress")
        self._running = True
        try:
            for index in range(polls):
                if index:
                    await asyncio.sleep(0.05)
                if self._loop.backend.repository is not self._repository:
                    raise ValueError("proof_authority_changed")
                revision = _revision(self._repository, self._keys)
                if revision != self._last:
                    fence = _RevisionFence(self._repository, self._keys, revision)
                    previous, self._support = self._support, None
                    # Only partition-local changes may carry a support hint.
                    # Drop it on global changes, cancellation or any failed guard.
                    replay = None
                    if self._reuse_temporal_support:
                        same_epoch = self._last is not None and self._last[0] == revision[0]
                        replay = _TemporalSupportReplay(previous if same_epoch else None)
                    result = await self._refresh.refresh(
                        self._loop, self._contract, _fence=fence, _temporal_support=replay,
                    )
                    if replay is not None and type(result) is ProvenResearchResult:
                        self._support = replay.current
                    # A cancelled or fenced attempt has not consumed this change.
                    # An ordinary partial (e.g. an empty range) has: do not spin.
                    if result.reason != "refresh_invalidated":
                        self._last = revision
                    return result
            return None
        finally:
            self._running = False
