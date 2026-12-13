"""Explicit SQLite registration of deterministic closed-census decisions.

The trusted host owns set_access and supplies the authenticated actor and purpose
independently of query text. A ticket has no content, grants no access and never
authorizes a tool call or a network send. Only local metadata is committed.
"""

from copy import deepcopy
from dataclasses import asdict, dataclass
from time import time_ns
from uuid import uuid4

from ..domain import MemoryChannel
from .evidence_research import EvidenceResearchLoop
from .evidence_research_adapters import SQLiteResearchBackend
from .evidence_research_contracts import QueryContract, bounded_text, digest


@dataclass(frozen=True, slots=True)
class CensusTicket:
    store_id: str
    attempt_id: str
    result_sha256: str


def _valid_ticket(ticket):
    return type(ticket) is CensusTicket and not any(
        type(value) is not str or len(value) != length
        or any(char not in "0123456789abcdef" for char in value)
        for value, length in (
            (ticket.store_id, 32), (ticket.attempt_id, 32), (ticket.result_sha256, 64),
        )
    )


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


def _access_key(scope, actor, purpose, domain):
    bounded_text(actor, "actor", 128)
    bounded_text(purpose, "purpose", 128)
    bounded_text(domain, "domain", 128)
    return digest(("census-access/1", scope.partition_key(), actor, purpose, domain))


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
        gate = self.backend.kernel.restore_readiness
        async with self.backend.serving_access(self.scope):
            async with self.backend.repository.unit_of_work() as uow:
                await self.backend._check_restore_in_uow(uow)
                result = await uow.run_sync(callback, *args)
                if gate is not None:
                    gate.confirm_active(self.backend.repository)
                return result

    async def set_access(self, *, actor, purpose, domain, allowed):
        """Trusted administrative operation. A grant binds the exact registered policy."""
        key = _access_key(self.scope, actor, purpose, domain)
        policy = self.backend.policies.get(domain)
        if type(allowed) is not bool or (allowed and (policy is None or not policy.restricted)):
            raise ValueError("invalid_census_grant")
        spec = digest(asdict(policy)) if policy is not None else ""
        await self._transaction(_set_access, key, spec, allowed)

    def _context(self, contract, actor, purpose):
        if (type(contract) is not QueryContract or len(contract.requirements) != 1
                or contract.query.scope != self.scope or self.scope != self.backend.bound_scope
                or contract.actor != actor or contract.registered_question is not None
                or contract.identity_review_sha256 is not None
                or contract.query.known_at is not None or contract.query.valid_at is not None
                or MemoryChannel.SEMANTIC not in contract.query.channels):
            raise ValueError("invalid_delivery_contract")
        req = contract.requirements[0]
        if (req.kind not in ("enumeration", "absence") or req.allowed_routes != ("census",)
                or req.coverage_domain not in self.backend.policies
                or not self.backend.policies[req.coverage_domain].restricted):
            raise ValueError("restricted_census_required")
        access = _access_key(self.scope, actor, purpose, req.coverage_domain)
        request = digest(("census-request/1", self.scope.partition_key(), contract.query.request_id))
        return request, access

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
        if req.kind == "absence" and receipt.source_versions:
            return None
        answer = EvidenceResearchLoop._render(contract, None, {}, {req.id: receipt})
        binding = digest((
            "census-registration/1", store, access, grant[0], contract.fingerprint,
            receipt.snapshot_sha256, receipt.evidence_keys,
        ))
        return binding, digest((binding, answer)), len(receipt.source_versions)

    async def prepare(self, contract, *, actor, purpose, ttl_seconds=60):
        """Return an opaque reference. Retries neither replace nor extend an attempt."""
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 3600:
            raise ValueError("invalid_delivery_ttl")
        contract = deepcopy(contract)
        request, access = self._context(contract, actor, purpose)
        return await self._transaction(self._prepare, contract, request, access, ttl_seconds)

    def _prepare(self, db, contract, request, access, ttl):
        store = _store(db)
        resolved = self._resolve(db, contract, access, store) if store else None
        if resolved is None:
            raise PermissionError("census_decision_unavailable")
        binding, result, _ = resolved
        row = db.execute(
            "SELECT attempt_id,binding,result_sha256,issued_ns,expires_ns "
            "FROM research_delivery_attempts WHERE request_key=?", (request,),
        ).fetchone()
        now = time_ns()
        if row is not None:
            if row[1] != binding or row[2] != result or not row[3] <= now < row[4]:
                raise ValueError("delivery_request_already_used")
            return CensusTicket(store, row[0], result)
        attempt = uuid4().hex
        db.execute(
            "INSERT INTO research_delivery_attempts VALUES(?,?,?,?,?,?,NULL)",
            (request, attempt, binding, result, now, now + ttl * 1_000_000_000),
        )
        return CensusTicket(store, attempt, result)

    async def commit(self, ticket, contract, *, actor, purpose):
        """Return a status only. Re-check even a previously accepted request."""
        if not _valid_ticket(ticket):
            return "invalid_ticket"
        contract = deepcopy(contract)
        try:
            request, access = self._context(contract, actor, purpose)
        except ValueError:
            return "invalid_context"
        return await self._transaction(self._commit, ticket, contract, request, access)

    def _validate(self, db, ticket, contract, request, access):
        store = _store(db)
        if not store or store != ticket.store_id:
            return "wrong_store", None, None
        row = db.execute(
            "SELECT binding,result_sha256,issued_ns,expires_ns,registered_ns "
            "FROM research_delivery_attempts "
            "WHERE request_key=? AND attempt_id=?", (request, ticket.attempt_id),
        ).fetchone()
        if row is None or row[1] != ticket.result_sha256:
            return "invalid_ticket", None, None
        if not row[2] <= time_ns() < row[3]:
            return "expired", None, None
        resolved = self._resolve(db, contract, access, store)
        if resolved is None or resolved[:2] != (row[0], row[1]):
            return "stale_decision", None, None
        now = time_ns()
        if not row[2] <= now < row[3]:
            return "expired", None, None
        return ("already_registered" if row[4] is not None else "prepared"), resolved[2], now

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
