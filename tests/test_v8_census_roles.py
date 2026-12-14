"""One public contract for local census handoff on SQLite and PostgreSQL."""

import asyncio
from dataclasses import fields, replace
from functools import partial

import pytest
import test_atom_admission as base
from test_purge_restore import backup_copy
from test_v8_postgres_census import AUTH, END, START, grant, ledger_for, observe, query
from test_v8_postgres_restore import export_streams, gate_for, replay_streams

from agent_memory import AgentMemory
from agent_memory.retrieval.census import CensusPolicy, CensusWindow
from agent_memory.retrieval.census_handoff import CensusRoute, CensusSummary
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.sqlite_census_delivery import SQLiteCensusDelivery
from agent_memory.retrieval.sqlite_census_handoff import SQLiteCensusHandoff

store = base.store
ROUTE = CensusRoute(AUTH["actor"], "Kai", "auditor", AUTH["purpose"], "aug")
WINDOW = CensusWindow(START, END)


async def sender_granted(repository, kernel, scope):
    if hasattr(repository, "pool"):
        from agent_memory_postgres.census import PostgresCensusHandoff

        ledger = await ledger_for(kernel, scope)
        link, write = PostgresCensusHandoff(ledger), partial(observe, ledger)
    else:
        policy = CensusPolicy("aug", "project", current_revisions=True, window=WINDOW)
        memory = AgentMemory(kernel, scope)
        backend = SQLiteResearchBackend.from_memory(memory, census_policies=(policy,))
        await backend.enable_census_epochs(scope)
        ledger = SQLiteCensusDelivery(backend)
        link = SQLiteCensusHandoff(ledger)

        async def write(revision, when):
            await backend.observe_census_revision(
                "aug", source_id="job", revision=revision, content="project",
                occurred_at=when, actor="host",
            )

    await grant(ledger)
    return ledger, link, write


async def registered(ledger, contract):
    ticket = await ledger.prepare(contract, **AUTH)
    assert await ledger.commit(ticket, contract, **AUTH) == "accepted"
    return ticket, contract, ROUTE


async def denied(link, args):
    for operation in (link.stage, link.accept, link.read):
        with pytest.raises(PermissionError):
            await operation(*args)


def test_each_boundary_rechecks_registration_and_only_releases_a_current_summary(store):
    async def run():
        async with store() as (engine, kernel, scope, _):
            ledger, link, write = await sender_granted(engine.repository, kernel, scope)
            await write(1, START)
            contract = query(scope, "one")
            args = await ledger.prepare(contract, **AUTH), contract, ROUTE
            await link.set_route(ROUTE, allowed=True)
            await denied(link, args)
            assert await ledger.commit(args[0], contract, **AUTH) == "accepted"
            with pytest.raises(PermissionError):
                await link.accept(*args)
            assert await link.stage(*args) == "staged"
            assert await link.stage(*args) == "already_staged"
            with pytest.raises(PermissionError):
                await link.read(*args)
            assert await link.accept(*args) == "accepted"
            assert await link.accept(*args) == "already_accepted"
            value = await link.read(*args)
            assert {f.name for f in fields(value)} == {
                "domain", "kind", "count", "window", "proof_sha256",
            }
            assert value == CensusSummary("aug", "enumeration", 1, WINDOW, value.proof_sha256)
            assert len(bytes.fromhex(value.proof_sha256)) == 32
            await write(2, END)
            await denied(link, args)
            empty = await registered(ledger, query(scope, "zero", "absence"))
            await link.stage(*empty)
            await link.accept(*empty)
            assert (await link.read(*empty)).count == 0
            await write(3, START)
            await denied(link, empty)
            await denied(link, args)

    asyncio.run(run())


@pytest.mark.parametrize("side", ["sender", "recipient"])
def test_regrant_does_not_reactivate_pending_or_accepted_requests(store, side):
    async def run():
        async with store() as (engine, kernel, scope, _):
            ledger, link, _ = await sender_granted(engine.repository, kernel, scope)
            done = await registered(ledger, query(scope, "done"))
            await denied(link, done)
            await link.set_route(ROUTE, allowed=True)
            await link.stage(*done)
            await link.accept(*done)
            pending = await registered(ledger, query(scope, "pending"))
            await link.stage(*pending)
            change = partial(grant, ledger) if side == "sender" else partial(link.set_route, ROUTE)
            for allowed in (False, True):
                await change(allowed=allowed)
                await denied(link, pending)
                await denied(link, done)
            fresh = await registered(ledger, query(scope, "fresh"))
            assert await link.stage(*fresh) == "staged"
            assert await link.accept(*fresh) == "accepted"

    asyncio.run(run())


def test_accepted_role_loses_access_at_the_original_deadline(store, monkeypatch):
    async def run():
        async with store() as (engine, kernel, scope, _):
            ledger, link, _ = await sender_granted(engine.repository, kernel, scope)
            await link.set_route(ROUTE, allowed=True)
            now = 1_800_000_000_000_000_000
            monkeypatch.setattr(type(ledger).__module__ + ".time_ns", lambda: now)
            args = await registered(ledger, query(scope, "expiry"))
            await link.stage(*args)
            await link.accept(*args)
            now += 60_000_000_000
            await denied(link, args)

    asyncio.run(run())


def test_competing_authorized_recipients_cannot_redirect_an_inbox(store):
    async def run():
        async with store() as (engine, kernel, scope, _):
            ledger, link, _ = await sender_granted(engine.repository, kernel, scope)
            ticket, contract, _ = await registered(ledger, query(scope, "race"))
            routes = ROUTE, replace(ROUTE, recipient="Jo")
            for route in routes:
                await link.set_route(route, allowed=True)
            args = [(ticket, contract, route) for route in routes]
            results = await asyncio.gather(*(link.stage(*a) for a in args), return_exceptions=True)
            assert results.count("staged") == 1
            winner = results.index("staged")
            assert isinstance(results[1 - winner], PermissionError)
            receipts = await asyncio.gather(link.accept(*args[winner]), link.accept(*args[winner]))
            assert sorted(receipts) == ["accepted", "already_accepted"]
            await denied(link, args[1 - winner])

    asyncio.run(run())


@pytest.mark.parametrize("store", ["postgres"], indirect=True)
def test_restored_sender_still_needs_new_route_and_cannot_read_old_inbox(store, tmp_path):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            scope = replace(scope, session_id=None, user_id=None)
            ledger, link, _ = await sender_granted(engine.repository, kernel, scope)
            old = await registered(ledger, query(scope, "old"))
            await link.set_route(ROUTE, allowed=True)
            await link.stage(*old)
            await link.accept(*old)
            async with backup_copy(engine.repository, tmp_path) as (backup, restored):
                pins, streams = await export_streams(engine.repository, [scope], clock)
                gate = gate_for(pins, "roles")
                await gate.begin(backup)
                restored.restore_readiness = gate
                await replay_streams(gate, backup, streams, clock)
                assert await gate.complete(backup) == "ready"
                ledger, link, _ = await sender_granted(backup, restored, scope)
                fresh = await registered(ledger, query(scope, "fresh"))
                await denied(link, fresh)
                await link.set_route(ROUTE, allowed=True)
                await denied(link, old)
                assert await link.stage(*fresh) == "staged"
                assert await link.accept(*fresh) == "accepted"

    asyncio.run(run())
