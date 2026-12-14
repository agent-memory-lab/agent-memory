"""Black-box decision contracts for a real PostgreSQL census and physical restore."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime

import pytest
import test_atom_admission as base
from test_purge_restore import backup_copy, erase
from test_v8_postgres_restore import (
    export_streams,
    gate_for,
    independent_repository,
    kernel_for,
    replay_streams,
    wait_for_advisory_waiter,
)

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryEvent, MemoryQuery
from agent_memory.retrieval.evidence_research import EvidenceRequirement, QueryContract

store = base.store
pytestmark = pytest.mark.parametrize("store", ["postgres"], indirect=True)
START = datetime(2025, 8, 1, tzinfo=UTC)
END = datetime(2025, 9, 1, tzinfo=UTC)
AUTH = {"actor": "Lin", "purpose": "audit"}


async def ledger_for(kernel, scope, **limits):
    from agent_memory_postgres.census import PostgresCensusDelivery

    from agent_memory.retrieval.census import CensusPolicy, CensusWindow

    policy = CensusPolicy(
        "aug", "project", current_revisions=True, window=CensusWindow(START, END), **limits,
    )
    ledger = PostgresCensusDelivery(AgentMemory(kernel, scope), policy)
    await ledger.register()
    return ledger


def query(scope, request, kind="enumeration", **options):
    return QueryContract(
        MemoryQuery(scope, "projects", request_id=request, **options),
        (EvidenceRequirement("rows", "project", kind, ("census",), "aug"),),
        actor=AUTH["actor"],
    )


async def grant(ledger, allowed=True):
    await ledger.set_access(domain="aug", allowed=allowed, **AUTH)


async def observe(ledger, revision=1, when=START, source="job", content="project"):
    return await ledger.observe(
        source_id=source, revision=revision, content=content, occurred_at=when, actor="host",
    )


def test_two_pools_register_once_and_same_revision_replay_keeps_ticket(store):
    async def run():
        async with store() as (engine, kernel, scope, _):
            first = await ledger_for(kernel, scope)
            await grant(first)
            async with independent_repository(engine.repository) as reopened:
                second = await ledger_for(kernel_for(reopened), scope)
                both = (first, second)
                a, b = await asyncio.gather(*(observe(x) for x in both))
                assert a.event_id == b.event_id and a.duplicate != b.duplicate
                contract = query(scope, "race")
                t1, t2 = await asyncio.gather(*(x.prepare(contract, **AUTH) for x in both))
                assert t1 == t2
                assert (await observe(second)).duplicate
                with pytest.raises(ValueError):
                    await observe(second, content="conflicting revision")
                results = await asyncio.gather(*(x.commit(t1, contract, **AUTH) for x in both))
                assert sorted(results) == ["accepted", "already_registered"]
            assert await first.commit(t1, contract, **AUTH) == "already_registered"

    asyncio.run(run())


def test_session_time_zone_does_not_change_a_ticket(store):
    async def run():
        async with store() as (engine, kernel, scope, _):
            ledger = await ledger_for(kernel, scope)
            await grant(ledger)
            await observe(ledger)
            contract = query(scope, "timezone")
            ticket = await ledger.prepare(contract, **AUTH)
            async with independent_repository(engine.repository) as reopened:
                async with reopened.pool.connection() as db:
                    await db.execute("SET TIME ZONE 'Asia/Shanghai'")
                other = await ledger_for(kernel_for(reopened), scope)
                assert await other.commit(ticket, contract, **AUTH) == "accepted"

    asyncio.run(run())


def test_new_protection_on_inherited_source_blocks_prepared_result(store):
    async def run():
        async with store() as (engine, kernel, scope, _):
            ledger = await ledger_for(kernel, scope)
            await grant(ledger)
            parent = replace(scope, session_id=None)
            source = await observe(await ledger_for(kernel, parent))
            contract = query(scope, "protected")
            ticket = await ledger.prepare(contract, **AUTH)
            async with engine.repository.pool.connection() as db:
                await db.execute(
                    "INSERT INTO agent_memory_admission_tombstones VALUES(%s,%s,NULL)",
                    (parent.partition_key(), source.event_id),
                )
            assert await ledger.commit(ticket, contract, **AUTH) == "stale_decision"
            with pytest.raises(PermissionError):
                await ledger.prepare(query(scope, "protected-again"), **AUTH)

    asyncio.run(run())


def test_other_permitted_purpose_cannot_reuse_a_prepared_request(store, monkeypatch):
    async def run():
        async with store() as (_, kernel, scope, _):
            ledger = await ledger_for(kernel, scope)
            await grant(ledger)
            other = dict(AUTH, purpose="export")
            await ledger.set_access(domain="aug", allowed=True, **other)
            contract = query(scope, "purpose")
            ticket = await ledger.prepare(contract, **AUTH)
            with pytest.raises(ValueError):
                await ledger.prepare(contract, **other)
            assert await ledger.commit(ticket, contract, **other) == "stale_decision"
            altered = replace(ticket, result_sha256="0" * 64)
            with monkeypatch.context() as patch:
                patch.setattr(ledger, "_snapshot", None)  # invalid tickets never read content
                assert await ledger.commit(altered, contract, **AUTH) == "invalid_ticket"
            assert await ledger.commit(ticket, contract, **AUTH) == "accepted"

    asyncio.run(run())


def test_regrant_cannot_restore_registered_or_pending_ticket(store):
    async def run():
        async with store() as (_, kernel, scope, _):
            ledger = await ledger_for(kernel, scope)
            await grant(ledger)
            a, b = query(scope, "done"), query(scope, "pending")
            done, pending = await ledger.prepare(a, **AUTH), await ledger.prepare(b, **AUTH)
            assert await ledger.commit(done, a, **AUTH) == "accepted"
            await grant(ledger, False)
            fresh = query(scope, "fresh")
            with pytest.raises(PermissionError):
                await ledger.prepare(fresh, **AUTH)
            await grant(ledger)
            assert await ledger.commit(done, a, **AUTH) == "stale_decision"
            assert await ledger.commit(pending, b, **AUTH) == "stale_decision"
            ticket = await ledger.prepare(fresh, **AUTH)
            assert await ledger.commit(ticket, fresh, **AUTH) == "accepted"

    asyncio.run(run())


def test_current_revision_precedes_window_and_same_value_roundtrip_invalidates(store):
    async def run():
        async with store() as (_, kernel, scope, _):
            ledger = await ledger_for(kernel, scope)
            await grant(ledger)
            await observe(ledger)
            count, empty = query(scope, "in"), query(scope, "out", "absence")
            inside = await ledger.prepare(count, **AUTH)
            with pytest.raises(PermissionError):
                await ledger.prepare(empty, **AUTH)
            await observe(ledger, 2, END)
            outside = await ledger.prepare(empty, **AUTH)
            await observe(ledger, 3, START)
            assert await ledger.commit(inside, count, **AUTH) == "stale_decision"
            assert await ledger.commit(outside, empty, **AUTH) == "stale_decision"

    asyncio.run(run())


def test_absence_tracks_empty_parent_but_ignores_sibling(store):
    async def run():
        async with store() as (_, kernel, scope, _):
            ledger = await ledger_for(kernel, scope)
            await grant(ledger)
            empty = query(scope, "empty", "absence")
            original = await ledger.prepare(empty, **AUTH)
            await observe(await ledger_for(kernel, replace(scope, session_id="other")))
            assert await ledger.prepare(empty, **AUTH) == original
            parent = replace(scope, session_id=None)
            added = await observe(await ledger_for(kernel, parent))
            await erase(kernel, parent, added.event_id)
            assert await ledger.commit(original, empty, **AUTH) == "stale_decision"
            fresh = query(scope, "recount", "absence")
            ticket = await ledger.prepare(fresh, **AUTH)
            assert await ledger.commit(ticket, fresh, **AUTH) == "accepted"

    asyncio.run(run())


@pytest.mark.parametrize("target", ["agent_memory_events CASCADE", "agent_memory_census_revisions"])
def test_truncate_invalidates_even_an_empty_range(store, target):
    async def run():
        async with store() as (engine, kernel, scope, _):
            ledger = await ledger_for(kernel, scope)
            await grant(ledger)
            empty = query(scope, "before", "absence")
            ticket = await ledger.prepare(empty, **AUTH)
            async with engine.repository.pool.connection() as connection:
                await connection.execute("TRUNCATE " + target)
            assert await ledger.commit(ticket, empty, **AUTH) == "stale_decision"
            await ledger.prepare(query(scope, "after", "absence"), **AUTH)

    asyncio.run(run())


@pytest.mark.parametrize("partial", [False, True])
def test_trigger_gap_blocks_prepare_and_repair_invalidates_prior_ticket(store, partial):
    async def run():
        async with store() as (engine, kernel, scope, _):
            ledger = await ledger_for(kernel, scope)
            await grant(ledger)
            old, fresh = query(scope, "old"), query(scope, "new")
            ticket = await ledger.prepare(old, **AUTH)
            async with engine.repository.pool.connection() as connection:
                await connection.execute(
                    "DROP TRIGGER agent_memory_census_change ON agent_memory_events"
                )
                if partial:
                    await connection.execute(
                        "CREATE TRIGGER agent_memory_census_change "
                        "AFTER INSERT OR UPDATE OF content OR DELETE ON agent_memory_events "
                        "FOR EACH ROW EXECUTE FUNCTION agent_memory_advance_census_epoch()"
                    )
            with pytest.raises(PermissionError):
                await ledger.prepare(fresh, **AUTH)
            await engine.repository.initialize()
            assert await ledger.commit(ticket, old, **AUTH) == "stale_decision"
            await ledger.prepare(fresh, **AUTH)

    asyncio.run(run())


@pytest.mark.parametrize("committed, retry", [(False, "accepted"), (True, "already_registered")])
def test_retry_after_interruption_on_either_side_of_commit(store, monkeypatch, committed, retry):
    async def run():
        async with store() as (engine, kernel, scope, _):
            from agent_memory_postgres import census

            ledger = await ledger_for(kernel, scope)
            await grant(ledger)
            contract = query(scope, "interrupted")
            ticket = await ledger.prepare(contract, **AUTH)
            write = census.serving_write

            @asynccontextmanager
            async def interrupted(repository):
                async with write(repository) as uow:
                    yield uow
                    if not committed:
                        raise ConnectionError("before commit")
                raise ConnectionError("lost acknowledgement")

            with monkeypatch.context() as patch:
                patch.setattr(census, "serving_write", interrupted)
                message = "lost acknowledgement" if committed else "before commit"
                with pytest.raises(ConnectionError, match=message):
                    await ledger.commit(ticket, contract, **AUTH)
            async with independent_repository(engine.repository) as reopened:
                other = await ledger_for(kernel_for(reopened), scope)
                assert await other.commit(ticket, contract, **AUTH) == retry
                assert await other.commit(ticket, contract, **AUTH) == "already_registered"

    asyncio.run(run())


def test_commit_rechecks_original_deadline_after_namespace_wait(store, monkeypatch):
    async def run():
        async with store() as (engine, kernel, scope, _):
            from agent_memory_postgres import admission, census

            ledger = await ledger_for(kernel, scope)
            await grant(ledger)
            now = census.time_ns()
            monkeypatch.setattr(census, "time_ns", lambda: now)
            contract = query(scope, "blocked")
            ticket = await ledger.prepare(contract, ttl_seconds=1, **AUTH)
            assert await ledger.prepare(contract, **AUTH) == ticket
            waiting = asyncio.get_running_loop().create_future()
            lock = admission.lock_scope

            async def observe_lock(connection, owner):
                if not waiting.done():
                    waiting.set_result(connection.info.backend_pid)
                await lock(connection, owner)

            async with asyncio.timeout(10), asyncio.TaskGroup() as group:
                async with engine.repository.unit_of_work() as blocker:
                    await blocker.lock_admission_scope(scope)
                    monkeypatch.setattr(admission, "lock_scope", observe_lock)
                    attempt = group.create_task(ledger.commit(ticket, contract, **AUTH))
                    await wait_for_advisory_waiter(engine.repository, await waiting)
                    now += 1_000_000_000
            assert attempt.result() == "expired"
            with pytest.raises(ValueError):
                await ledger.prepare(contract, **AUTH)

    asyncio.run(run())


@pytest.mark.parametrize("reason", ["unknown", "scan", "rows", "bytes", "tokens"])
def test_incomplete_coverage_refuses_decision(store, reason):
    async def run():
        async with store() as (_, kernel, scope, _):
            limits = {
                "scan": {"max_scan": 1, "max_rows": 1}, "rows": {"max_rows": 1},
            }.get(reason, {})
            ledger = await ledger_for(kernel, scope, **limits)
            await grant(ledger)
            await observe(ledger)
            await ledger.prepare(query(scope, "control", token_budget=64), **AUTH)
            if reason == "unknown":
                await kernel.ingest_event(MemoryEvent(scope, "project", "raw", occurred_at=END))
            else:
                content = {"bytes": "a" * 257, "tokens": "项" * 65}.get(reason, "other")
                await observe(
                    ledger, when=END if reason == "scan" else START, source="job2", content=content,
                )
            with pytest.raises(PermissionError):
                await ledger.prepare(query(scope, "limited", token_budget=64), **AUTH)

    asyncio.run(run())


def test_physical_restore_rotates_authority_but_preserves_request_history(store, tmp_path):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            ledger = await ledger_for(kernel, scope)
            await grant(ledger)
            await observe(ledger)
            old, fresh = query(scope, "old"), query(scope, "fresh")
            ticket = await ledger.prepare(old, **AUTH)
            assert await ledger.commit(ticket, old, **AUTH) == "accepted"
            async with backup_copy(engine.repository, tmp_path) as (backup, restored):
                owners = [scope, replace(scope, user_id=None), replace(scope, session_id=None),
                          MemoryScope(scope.tenant_id, scope.namespace)]
                pins, streams = await export_streams(engine.repository, owners, clock)
                gate = gate_for(pins, "restore-census")
                await gate.begin(backup)
                restored.restore_readiness = gate
                await replay_streams(gate, backup, streams, clock)
                assert await gate.complete(backup) == "ready"
                after = await ledger_for(restored, scope)
                with pytest.raises(PermissionError):
                    await after.prepare(fresh, **AUTH)
                await grant(after)
                assert await after.commit(ticket, old, **AUTH) == "wrong_store"
                with pytest.raises(ValueError):
                    await after.prepare(old, **AUTH)
                renewed = await after.prepare(fresh, **AUTH)
                assert renewed.store_id != ticket.store_id
                assert await gate.begin(backup) == "ready"
                assert await after.commit(renewed, fresh, **AUTH) == "accepted"
                next_gate = gate_for(pins, "another-restore")
                await next_gate.begin(backup)
                restored.restore_readiness = next_gate
                await replay_streams(next_gate, backup, streams, clock)
                assert await next_gate.complete(backup) == "ready"
                assert await after.commit(renewed, fresh, **AUTH) == "wrong_store"
                with pytest.raises(PermissionError):
                    await after.prepare(query(scope, "again"), **AUTH)

    asyncio.run(run())
