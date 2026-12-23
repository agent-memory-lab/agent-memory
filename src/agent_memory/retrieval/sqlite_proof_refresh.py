"""Opt-in, file-backed source change detection for native open questions.

A database-wide nonce covers inserts, updates and deletes, even on previously
empty ranges. Deliberately exclude retrieval telemetry, decision journals and
model accounting: those writes must not schedule another read. Changes outside
the watched tables (including time, external policy and restores) require host
invalidation. No background task, cached answers or cross-process publication.
"""
import asyncio
import sqlite3
from contextlib import closing

from .evidence_research import EvidenceResearchLoop
from .evidence_research_adapters import SQLiteResearchBackend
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


def _installed(db):
    return dict(db.execute(
        "SELECT name,sql FROM sqlite_master WHERE type='trigger' AND name GLOB 'open_proof_watch_*'"
    ))


def _install(repository):
    with repository._connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS open_proof_epoch "
                   "(id INTEGER PRIMARY KEY CHECK(id=1), revision TEXT NOT NULL)")
        installed = _installed(db)
        if any(_TRIGGERS.get(k) != v for k, v in installed.items()):
            raise ValueError("proof_trigger_mismatch")
        if installed != _TRIGGERS:
            for name, statement in _TRIGGERS.items():
                if name not in installed:
                    db.execute(statement)
            # Reinstallation cannot attest to writes during the gap.
            db.execute("REPLACE INTO open_proof_epoch VALUES(1,hex(randomblob(16)))")


def _revision(repository):
    # One fresh snapshot per boundary, no SQLite lock held across callbacks.
    with closing(repository._connect()) as db:
        db.execute("PRAGMA busy_timeout=0")
        db.execute("BEGIN")
        if _installed(db) != _TRIGGERS:
            raise ValueError("proof_trigger_unavailable")
        row = db.execute("SELECT revision FROM open_proof_epoch WHERE id=1").fetchone()
        if row is None or type(row[0]) is not str or len(row[0]) != 32:
            raise ValueError("proof_revision_unavailable")
        return row[0]


class _RevisionFence(asyncio.Event):
    """Sample before each budgeted callback and once after the final await."""

    def __init__(self, repository, expected):
        super().__init__()
        self.repository = repository
        self.expected = expected

    def is_set(self):
        if not super().is_set():
            try:
                if _revision(self.repository) != self.expected:
                    self.set()
            except (sqlite3.Error, ValueError):
                self.set()
        return super().is_set()


class SQLiteProofWatch:
    """One bounded wait, at most one execution. None never authorizes reuse."""

    def __init__(self, loop, contract):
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
        self._refresh = OpenProofRefresh(contract)
        self._last = None
        self._running = False

    @classmethod
    async def open(cls, loop, contract):
        watch = cls(loop, contract)
        await asyncio.to_thread(_install, watch._repository)
        return watch

    def invalidate(self):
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
                revision = _revision(self._repository)
                if revision != self._last:
                    fence = _RevisionFence(self._repository, revision)
                    result = await self._refresh.refresh(self._loop, self._contract, _fence=fence)
                    # A cancelled or fenced attempt has not consumed this change.
                    # An ordinary partial (e.g. an empty range) has: do not spin.
                    if result.reason != "refresh_invalidated":
                        self._last = revision
                    return result
            return None
        finally:
            self._running = False
