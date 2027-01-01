"""Opt-in, local registration of one current-revision census on a native PostgreSQL kernel."""

from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass
from time import time_ns

from agent_memory.operations.restore_readiness import serving_write
from agent_memory.retrieval.census import (
    CensusPolicy,
    access_key,
    append_revision,
    check_ttl,
    decision,
    delivery_context,
    prepare_attempt,
    registration_status,
    revision_event,
    ticket_error,
    valid_ticket,
)
from agent_memory.retrieval.census_handoff import CensusHandoff, summary_for, transition
from agent_memory.retrieval.evidence_research_contracts import digest
from agent_memory.retrieval.fact_lookup import is_fact_event, visible_partitions
from agent_memory.retrieval.packing import token_estimate

from . import admission
from .repository import PostgresMemoryRepository


@dataclass(frozen=True, slots=True)
class _LockedCensus:
    store: str
    attempt: dict | None
    counters: list | None
    grants: dict[str, int]


class PostgresCensusDelivery:
    """The host authenticates actors and owns grants. Tickets never contain source text."""

    def __init__(self, memory, policy):
        self._kernel = memory.provider
        self._repo = getattr(self._kernel, "_repository", None)
        if type(self._repo) is not PostgresMemoryRepository:
            raise ValueError("postgres_agent_memory_required")
        if type(policy) is not CensusPolicy or not (
            policy.current_revisions or is_fact_event(policy.event_type)
        ):
            raise ValueError("revision_or_correction_census_required")
        self._scope, self._limits, self._policy = memory.scope, memory.limits, policy
        self._spec = digest(asdict(policy))
        self._keys = sorted(visible_partitions(self._scope))

    @property
    def scope(self):
        return self._scope

    @asynccontextmanager
    async def _transaction(self):
        async with (
            self._kernel.serving_access(self._scope) as gate,
            serving_write(self._repo) as uow,
        ):
            await uow.lock_admission_scope(self._scope)
            yield uow, gate

    async def register(self):
        """Register even empty inherited ranges. Reopening preserves their epochs."""
        async with self._transaction() as (uow, gate):
            if gate is not None:
                gate.require_partitions(self._keys)
            await uow.connection.execute(
                "INSERT INTO agent_memory_census_epochs(partition_key,event_type) "
                "SELECT unnest(%s::text[]), %s ON CONFLICT DO NOTHING",
                (self._keys, self._policy.event_type),
            )
            if not await self._versions(uow.connection):
                raise ValueError("census_versions_unavailable")

    async def _versions(self, db):
        cursor = await db.execute(
            "SELECT partition_key,registration,epoch FROM agent_memory_census_epochs "
            "WHERE partition_key=ANY(%s) AND event_type=%s "
            "AND agent_memory_census_tracking_ready() ORDER BY partition_key FOR UPDATE",
            (self._keys, self._policy.event_type),
        )
        rows = await cursor.fetchall()
        return rows if len(rows) == len(self._keys) else None

    async def observe(self, *, source_id, revision, content, occurred_at, actor):
        identity, event = revision_event(
            self._scope, self._policy, self._limits, source_id=source_id, revision=revision,
            content=content, occurred_at=occurred_at, actor=actor,
        )
        async with self._transaction() as (uow, _):
            db = uow.connection
            if not await self._versions(db):
                raise ValueError("census_versions_unavailable")
            cursor = await db.execute(
                "SELECT revision,event_id FROM agent_memory_census_revisions "
                "WHERE partition_key=%s AND event_type=%s AND source_key=%s AND is_current",
                identity,
            )
            head = await cursor.fetchone()
            current = (head["revision"], head["event_id"]) if head else None
            result = await append_revision(uow, event, current)
            if result.duplicate:
                return result
            if head:
                await db.execute(
                    "UPDATE agent_memory_census_revisions SET is_current=false WHERE event_id=%s",
                    (head["event_id"],),
                )
            await db.execute(
                "INSERT INTO agent_memory_census_revisions VALUES(%s,%s,%s,%s,%s,true)",
                (*identity, revision, event.id),
            )
            return result

    async def set_access(self, *, actor, purpose, domain, allowed):
        await self._grant(access_key(self._scope, actor, purpose, domain), domain, allowed)

    async def _grant(self, key, domain, allowed):
        if type(allowed) is not bool or domain != self._policy.domain:
            raise ValueError("invalid_census_grant")
        async with self._transaction() as (uow, _):
            await uow.connection.execute(
                "INSERT INTO agent_memory_census_access AS a VALUES(%s,%s,%s,1) "
                "ON CONFLICT(access_key) DO UPDATE SET policy_hash=excluded.policy_hash, "
                "allowed=excluded.allowed, generation=a.generation+1 "
                "WHERE a.allowed<>excluded.allowed OR a.policy_hash<>excluded.policy_hash",
                (key, self._spec, allowed),
            )

    async def _snapshot(self, db, contract):
        # Read at most max_scan + 1 headers. Check unknown rows before filtering
        # by time, then enforce the byte limit before fetching any content.
        policy = self._policy
        where, params = self._repo._visible_scope_clause(self._scope)
        cursor = await db.execute(
            "SELECT id,occurred_at,octet_length(content) AS size,is_current "
            "FROM agent_memory_events e LEFT JOIN agent_memory_census_revisions h "
            "ON (e.id,e.partition_key,e.event_type)=(h.event_id,h.partition_key,h.event_type) "
            f"WHERE {where} AND e.partition_key=ANY(%s) AND e.event_type=%s "
            "AND archived_at IS NULL LIMIT %s",
            (*params, self._keys, policy.event_type, policy.max_scan + 1),
        )
        headers = await cursor.fetchall()
        if len(headers) > policy.max_scan:
            return None
        if policy.current_revisions:
            if any(h["is_current"] is None for h in headers):
                return None
            headers = [h for h in headers if h["is_current"]]
        window = policy.window
        selected = [h for h in headers
                    if window is None or window.start <= h["occurred_at"] < window.end]
        budget = contract.query.token_budget
        if (len(selected) > min(policy.max_rows, contract.limits.max_evidence_items)
                or sum(h["size"] for h in selected) > budget * 4):
            return None
        ids = [h["id"] for h in selected]
        if not ids:
            return ()
        if set(ids).intersection(await admission.protected_sources(db, self._scope)):
            return None
        cursor = await db.execute(
            "SELECT id,event_type,content,occurred_at AT TIME ZONE 'UTC' AS occurred_at "
            "FROM agent_memory_events "
            "WHERE id=ANY(%s) ORDER BY id", (ids,),
        )
        rows = await cursor.fetchall()
        if len(rows) != len(ids) or sum(token_estimate(r["content"]) for r in rows) > budget:
            return None
        return tuple((r["id"], digest(r)) for r in rows)

    def _context(self, contract, actor, purpose):
        return delivery_context(
            self._scope, {self._policy.domain: self._policy}, contract, actor, purpose,
        )

    async def _load(self, db, request, *keys):
        cursor = await db.execute(
            "SELECT store_id FROM agent_memory_census_store WHERE singleton=1"
        )
        row = await cursor.fetchone()
        if not row:
            raise PermissionError("census_store_unavailable")
        counters = await self._versions(db)
        cursor = await db.execute(
            "SELECT access_key,generation FROM agent_memory_census_access "
            "WHERE access_key=ANY(%s) AND policy_hash=%s AND allowed "
            "ORDER BY access_key FOR UPDATE", (list(keys), self._spec),
        )
        grants = {r["access_key"]: r["generation"] for r in await cursor.fetchall()}
        cursor = await db.execute(
            "SELECT * FROM agent_memory_census_attempts WHERE request_key=%s FOR UPDATE",
            (request,),
        )
        return _LockedCensus(row["store_id"], await cursor.fetchone(), counters, grants)

    async def _resolve(self, db, contract, access, locked):
        if not locked.counters or access not in locked.grants:
            return None
        versions = await self._snapshot(db, contract)
        if versions is None:
            return None
        snapshot = digest(("postgres-census/1", self._spec, locked.counters, versions))
        return decision(
            contract, locked.store, access, locked.grants[access], snapshot, versions, len(versions),
        )

    async def prepare(self, contract, *, actor, purpose, ttl_seconds=60):
        check_ttl(ttl_seconds)
        contract = deepcopy(contract)
        request, access = self._context(contract, actor, purpose)
        async with self._transaction() as (uow, _):
            db = uow.connection
            locked = await self._load(db, request, access)
            resolved = await self._resolve(db, contract, access, locked)
            ticket, values = prepare_attempt(
                locked.store, request, resolved, locked.attempt, ttl_seconds, time_ns(),
            )
            if values:
                await db.execute(
                    "INSERT INTO agent_memory_census_attempts "
                    "(request_key,attempt_id,binding,result_sha256,issued_ns,expires_ns) "
                    "VALUES(%s,%s,%s,%s,%s,%s)",
                    values,
                )
            return ticket

    async def _validate(self, db, ticket, contract, access, locked):
        error = ticket_error(ticket, locked.store, locked.attempt, time_ns())
        if error:
            return error, None, None
        resolved = await self._resolve(db, contract, access, locked)
        now = time_ns()
        status = registration_status(locked.attempt, resolved, now)
        return status, resolved[2] if resolved else None, now

    async def commit(self, ticket, contract, *, actor, purpose):
        if not valid_ticket(ticket):
            return "invalid_ticket"
        contract = deepcopy(contract)
        try:
            request, access = self._context(contract, actor, purpose)
        except ValueError:
            return "invalid_context"
        async with self._transaction() as (uow, _):
            db = uow.connection
            locked = await self._load(db, request, access)
            status, _, now = await self._validate(db, ticket, contract, access, locked)
            if status != "prepared":
                return status
            cursor = await db.execute(
                "UPDATE agent_memory_census_attempts SET registered_ns=%s "
                "WHERE request_key=%s AND registered_ns IS NULL", (now, request),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("delivery_registration_not_written")
            return "accepted"


class PostgresCensusHandoff(CensusHandoff):
    """Only the already-locked attempt stores the binding and acceptance timestamp."""

    def __init__(self, ledger):
        if type(ledger) is not PostgresCensusDelivery:
            raise ValueError("census_delivery_required")
        self._ledger = ledger

    async def _execute(self, operation, ticket, contract, request, access, key):
        ledger = self._ledger
        async with ledger._transaction() as (uow, _):
            db = uow.connection
            locked = await ledger._load(db, request, access, key)
            if key not in locked.grants:
                raise PermissionError("census_handoff_unavailable")
            status, count, now = await ledger._validate(db, ticket, contract, access, locked)
            if status != "already_registered":
                raise PermissionError("census_handoff_unavailable")
            row = locked.attempt
            summary = summary_for(
                request, ticket, key, locked.grants[key], req=contract.requirements[0],
                window=ledger._policy.window, count=count,
            )
            result = transition(
                operation, summary, stored=row["recipient_binding"],
                accepted=row["accepted_ns"] is not None,
            )
            if result in ("staged", "accepted"):
                cursor = await db.execute(
                    "UPDATE agent_memory_census_attempts SET recipient_binding=%s,accepted_ns=%s "
                    "WHERE request_key=%s",
                    (summary.proof_sha256, now if result == "accepted" else None, request),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("census_inbox_not_written")
            return result
