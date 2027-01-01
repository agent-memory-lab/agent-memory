"""Explicit SQLite registration of deterministic closed-census decisions.

The trusted host owns set_access and supplies the authenticated actor and purpose
independently of query text. A ticket has no content, grants no access and never
authorizes a tool call or a network send. Only local metadata is committed.
"""

from copy import deepcopy
from dataclasses import asdict
from time import time_ns
from uuid import uuid4

from ..operations.restore_readiness import serving_write
from .census import (
    CensusTicket,
    access_key,
    check_ttl,
    decision,
    delivery_context,
    prepare_attempt,
    registration_status,
    ticket_error,
    valid_ticket,
)
from .evidence_research_adapters import SQLiteResearchBackend
from .evidence_research_contracts import digest

__all__ = ["CensusTicket", "SQLiteCensusDelivery"]


def _initialize(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS research_delivery_store ("
        "singleton INTEGER PRIMARY KEY CHECK(singleton=1), store_id TEXT NOT NULL)"
    )
    db.execute("INSERT OR IGNORE INTO research_delivery_store VALUES(1, ?)", (uuid4().hex,))
    db.execute(
        "CREATE TABLE IF NOT EXISTS research_delivery_access ("
        "access_key TEXT PRIMARY KEY, policy_hash TEXT NOT NULL, allowed INTEGER NOT NULL, "
        "generation INTEGER NOT NULL CHECK(typeof(generation)='integer' AND generation>0))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS research_delivery_attempts ("
        "request_key TEXT PRIMARY KEY, attempt_id TEXT UNIQUE NOT NULL, "
        "binding TEXT NOT NULL, result_sha256 TEXT NOT NULL, issued_ns INTEGER NOT NULL, "
        "expires_ns INTEGER NOT NULL, "
        "registered_ns INTEGER)"
    )


def _store(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='research_delivery_store'"
    ).fetchone():
        return None
    row = db.execute("SELECT store_id FROM research_delivery_store WHERE singleton=1").fetchone()
    return row[0] if row else None


def _set_access(db, key, policy_hash, allowed):
    _initialize(db)
    db.execute(
        "INSERT INTO research_delivery_access VALUES(?,?,?,1) "
        "ON CONFLICT(access_key) DO UPDATE SET policy_hash=excluded.policy_hash, "
        "allowed=excluded.allowed, generation=generation+1 "
        "WHERE allowed<>excluded.allowed OR policy_hash<>excluded.policy_hash",
        (key, policy_hash, int(allowed)),
    )


class SQLiteCensusDelivery:
    """Two short native transactions. No transaction spans a caller's work."""

    def __init__(self, backend):
        if type(backend) is not SQLiteResearchBackend or not backend._census_keys:
            raise ValueError("versioned_sqlite_backend_required")
        self.backend = backend
        self.scope = backend.bound_scope

    async def _transaction(self, callback, *args):
        async with (
            self.backend.serving_access(self.scope),
            serving_write(self.backend.repository) as uow,
        ):
            return await uow.run_sync(callback, *args)

    async def set_access(self, *, actor, purpose, domain, allowed):
        """Trusted administrative operation. A grant binds the exact registered policy."""
        await self._grant(access_key(self.scope, actor, purpose, domain), domain, allowed)

    async def _grant(self, key, domain, allowed):
        policy = self.backend.policies.get(domain)
        if type(allowed) is not bool or (allowed and (policy is None or not policy.restricted)):
            raise ValueError("invalid_census_grant")
        spec = digest(asdict(policy)) if policy is not None else ""
        await self._transaction(_set_access, key, spec, allowed)

    def _context(self, contract, actor, purpose):
        if self.scope != self.backend.bound_scope:
            raise ValueError("invalid_delivery_contract")
        return delivery_context(self.scope, self.backend.policies, contract, actor, purpose)

    def _resolve(self, db, contract, access, store):
        req = contract.requirements[0]
        policy = self.backend.policies[req.coverage_domain]
        grant = db.execute(
            "SELECT generation FROM research_delivery_access WHERE access_key=? "
            "AND policy_hash=? AND allowed=1", (access, digest(asdict(policy))),
        ).fetchone()
        if grant is None:
            return None
        # Use exactly the native coverage, admission, byte and row guards.
        # No free-form answer, user-provided count or model output is trusted.
        batch = self.backend._census_snapshot(db, contract, req)
        if (batch.partial_reason or len(batch.receipts) != 1
                or self.backend.policies.get(req.coverage_domain) != policy):
            return None
        receipt = batch.receipts[0]
        return decision(
            contract, store, access, grant[0], receipt.snapshot_sha256, receipt.evidence_keys,
            len(receipt.source_versions),
        )

    async def prepare(self, contract, *, actor, purpose, ttl_seconds=60):
        """Return an opaque reference. Retries neither replace nor extend an attempt."""
        check_ttl(ttl_seconds)
        contract = deepcopy(contract)
        request, access = self._context(contract, actor, purpose)
        return await self._transaction(self._prepare, contract, request, access, ttl_seconds)

    def _prepare(self, db, contract, request, access, ttl):
        store = _store(db)
        if not store:
            raise PermissionError("census_decision_unavailable")
        resolved = self._resolve(db, contract, access, store)
        row = db.execute(
            "SELECT attempt_id,binding,result_sha256,issued_ns,expires_ns "
            "FROM research_delivery_attempts WHERE request_key=?", (request,),
        ).fetchone()
        ticket, values = prepare_attempt(store, request, resolved, row, ttl, time_ns())
        if values:
            db.execute("INSERT INTO research_delivery_attempts VALUES(?,?,?,?,?,?,NULL)", values)
        return ticket

    async def commit(self, ticket, contract, *, actor, purpose):
        """Return a status only. Re-check even a previously accepted request."""
        if not valid_ticket(ticket):
            return "invalid_ticket"
        contract = deepcopy(contract)
        try:
            request, access = self._context(contract, actor, purpose)
        except ValueError:
            return "invalid_context"
        return await self._transaction(self._commit, ticket, contract, request, access)

    def _validate(self, db, ticket, contract, request, access):
        store = _store(db)
        row = db.execute(
            "SELECT * FROM research_delivery_attempts WHERE request_key=?", (request,),
        ).fetchone() if store else None
        error = ticket_error(ticket, store, row, time_ns())
        if error:
            return error, None, None
        resolved = self._resolve(db, contract, access, store)
        now = time_ns()
        status = registration_status(row, resolved, now)
        return status, resolved[2] if resolved else None, now

    def _commit(self, db, ticket, contract, request, access):
        status, _, now = self._validate(db, ticket, contract, request, access)
        if status != "prepared":
            return status
        updated = db.execute(
            "UPDATE research_delivery_attempts SET registered_ns=? "
            "WHERE request_key=? AND registered_ns IS NULL", (now, request),
        )
        if updated.rowcount != 1:
            raise RuntimeError("delivery_registration_not_written")
        return "accepted"
