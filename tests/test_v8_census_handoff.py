"""Local census handoff, tested through independent hosts and actual SQLite commits."""

import asyncio
import io
import multiprocessing
import os
import sqlite3
from contextlib import AsyncExitStack, closing
from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time_ns
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import ForgetMode, ForgetRequest, MemoryQuery
from agent_memory.operations.purge_restore import PurgeRestore
from agent_memory.operations.restore_readiness import RestoreReadiness
from agent_memory.operations.retention import RetentionError
from agent_memory.operations.sqlite_restore_readiness import SQLiteRestoreReadiness
from agent_memory.retrieval.evidence_research import EvidenceRequirement, QueryContract
from agent_memory.retrieval.evidence_research_adapters import (
    SQLiteCensusPolicy,
    SQLiteCensusWindow,
    SQLiteResearchBackend,
)
from agent_memory.retrieval.sqlite_census_delivery import SQLiteCensusDelivery
from agent_memory.retrieval.sqlite_census_handoff import (
    CensusRoute,
    CensusSummary,
    SQLiteCensusHandoff,
)

START = datetime(2025, 8, 1, tzinfo=UTC)
END = datetime(2025, 9, 1, tzinfo=UTC)
POLICY = SQLiteCensusPolicy(
    "aug", "project", window=SQLiteCensusWindow(START, END), current_revisions=True,
)
ROUTE = CensusRoute("sender-Lin", "recipient-Kai", "auditor", "team-audit", "aug")
DENIED = (PermissionError, ValueError)


async def _services(memory):
    backend = SQLiteResearchBackend.from_memory(memory, census_policies=(POLICY,))
    await backend.enable_census_epochs(memory.scope)
    ledger = SQLiteCensusDelivery(backend)
    return backend, ledger, SQLiteCensusHandoff(ledger)


def _lose_ack(path, ticket, contract):
    async def child():
        async with AgentMemory.local(path, scope=contract.query.scope) as memory:
            _, _, receiver = await _services(memory)
            status = await receiver.accept(ticket, contract, ROUTE)
            if status == "accepted":
                os._exit(45)
            raise AssertionError(status)

    asyncio.run(child())


def _query(scope, request="r1", kind="enumeration"):
    return QueryContract(
        MemoryQuery(scope, "Private project question", request_id=request),
        (EvidenceRequirement("rows", "project", kind, ("census",), ROUTE.domain),),
        actor=ROUTE.sender,
    )


async def _grant(ledger, allowed=True, route=ROUTE):
    await ledger.set_access(
        actor=route.sender, purpose=route.purpose, domain=route.domain, allowed=allowed,
    )


async def _register(ledger, contract):
    actor = {"actor": ROUTE.sender, "purpose": ROUTE.purpose}
    ticket = await ledger.prepare(contract, **actor)
    status = await ledger.commit(ticket, contract, **actor)
    if status != "accepted":
        raise AssertionError(status)
    return ticket, contract, ROUTE


class CensusHandoffTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.handles = await self.enterAsyncContext(AsyncExitStack())
        self.scope = MemoryScope("handoff", user_id="private-user")
        self.backend, self.ledger, self.link = await self._open()
        await _grant(self.ledger)
        self.event = await self._observe(1, START)
        self.args = await _register(self.ledger, _query(self.scope))

    async def _open(self, name="memory.db", scope=None):
        memory = await self.handles.enter_async_context(
            AgentMemory.local(self.home / name, scope=scope or self.scope)
        )
        return await _services(memory)

    async def _observe(self, revision, when):
        return await self.backend.observe_census_revision(
            ROUTE.domain, source_id="job-secret", revision=revision, content="Orion project",
            occurred_at=when, actor="host",
        )

    async def _denied(self, *args, link=None):
        for method in ("stage", "accept", "read"):
            with self.subTest(method=method), self.assertRaises(DENIED):
                await getattr(link or self.link, method)(*args)

    async def _stage(self):
        await self.link.set_route(ROUTE, allowed=True)
        self.assertEqual(await self.link.stage(*self.args), "staged")

    async def _accept(self):
        await self._stage()
        self.assertEqual(await self.link.accept(*self.args), "accepted")

    async def test_only_registered_staged_and_accepted_decisions_are_readable(self):
        await self._denied(*self.args)
        await self.link.set_route(ROUTE, allowed=True)
        pending = _query(self.scope, "pending")
        actor = {"actor": ROUTE.sender, "purpose": ROUTE.purpose}
        ticket = await self.ledger.prepare(pending, **actor)
        await self._denied(ticket, pending, ROUTE)
        self.assertEqual(await self.ledger.commit(ticket, pending, **actor), "accepted")
        with self.assertRaises(DENIED):
            await self.link.accept(*self.args)
        await self._stage()
        with self.assertRaises(DENIED):
            await self.link.read(*self.args)
        self.assertEqual(await self.link.accept(*self.args), "accepted")
        value = await self.link.read(*self.args)
        self.assertIs(type(value), CensusSummary)
        self.assertEqual({f.name for f in fields(value)}, {
            "domain", "kind", "count", "window", "proof_sha256",
        })
        self.assertEqual((value.domain, value.kind, value.count, value.window),
                         ("aug", "enumeration", 1, POLICY.window))
        self.assertRegex(value.proof_sha256, r"^[0-9a-f]{64}$")
        with self.assertRaises(FrozenInstanceError):
            value.count = 99
        for text in ("job-secret", "Orion", ROUTE.sender, "private-user", "Private project"):
            self.assertNotIn(text, repr(value))

    async def test_binding_survives_other_valid_routes_and_altered_requests(self):
        ticket, contract, _ = self.args
        await self._accept()
        for change in ({"recipient": "other-Kai"}, {"role": "manager"},
                       {"sender": "other-Lin"}, {"purpose": "export"}):
            other = replace(ROUTE, **change)
            await _grant(self.ledger, route=other)
            await self.link.set_route(other, allowed=True)
            await self._denied(ticket, replace(contract, actor=other.sender), other)
        for name in ("store_id", "result_sha256", "attempt_id"):
            original = getattr(ticket, name)
            altered = ("0" if original[0] != "0" else "1") + original[1:]
            await self._denied(replace(ticket, **{name: altered}), contract, ROUTE)
        await self._denied(ticket, _query(self.scope, "other-request"), ROUTE)
        altered = replace(contract, query=replace(contract.query, text="Other question"))
        await self._denied(ticket, altered, ROUTE)
        self.assertEqual((await self.link.read(*self.args)).count, 1)

    async def test_same_request_id_cannot_cross_store_or_partition(self):
        await self._accept()
        for name, scope in (("other.db", self.scope), ("memory.db", MemoryScope("other"))):
            _, ledger, link = await self._open(name, scope)
            await _grant(ledger)
            await link.set_route(ROUTE, allowed=True)
            fresh = await _register(ledger, _query(scope))
            await self._denied(self.args[0], fresh[1], ROUTE, link=link)
            self.assertEqual(await link.stage(*fresh), "staged")
            self.assertEqual(await link.accept(*fresh), "accepted")
            self.assertEqual((await link.read(*fresh)).count, 0)
        self.assertEqual((await self.link.read(*self.args)).count, 1)

    async def test_two_hosts_stage_and_accept_once_across_restarts(self):
        _, _, other = await self._open()
        await self.link.set_route(ROUTE, allowed=True)
        for operation, status in (("stage", "staged"), ("accept", "accepted")):
            outcomes = await asyncio.gather(
                getattr(self.link, operation)(*self.args), getattr(other, operation)(*self.args)
            )
            self.assertCountEqual(outcomes, (status, "already_" + status))
        first = await other.read(*self.args)
        await self.handles.aclose()
        _, _, reopened = await self._open()
        self.assertEqual(await reopened.accept(*self.args), "already_accepted")
        self.assertEqual(await reopened.read(*self.args), first)

    async def test_competing_recipients_cannot_redirect_an_existing_request(self):
        _, _, other = await self._open()
        args = (*self.args[:2], replace(ROUTE, recipient="another-recipient"))
        await self.link.set_route(ROUTE, allowed=True)
        await other.set_route(args[2], allowed=True)
        candidates = (self.args, args)
        outcomes = await asyncio.gather(
            self.link.stage(*self.args), other.stage(*args), return_exceptions=True,
        )
        self.assertEqual(outcomes.count("staged"), 1)
        winner = outcomes.index("staged")
        self.assertIsInstance(outcomes[1 - winner], DENIED)
        self.assertEqual(await other.accept(*candidates[winner]), "accepted")
        await self._denied(*candidates[1 - winner])

    async def test_lost_ack_after_receiver_exit_does_not_repeat_acceptance(self):
        await self._stage()
        worker = multiprocessing.get_context("spawn").Process(
            target=_lose_ack, args=(self.home / "memory.db", *self.args[:2]),
        )
        worker.start()
        try:
            await asyncio.to_thread(worker.join, 30)
            self.assertEqual(worker.exitcode, 45)
        finally:
            if worker.is_alive():
                worker.terminate()
                worker.join()
            worker.close()
        self.assertEqual(await self.link.accept(*self.args), "already_accepted")
        self.assertEqual((await self.link.read(*self.args)).count, 1)

    async def test_route_revocation_blocks_pending_and_accepted_even_after_regrant(self):
        _, _, admin = await self._open()
        await self._accept()
        pending = await _register(self.ledger, _query(self.scope, "pending"))
        await self.link.stage(*pending)
        await admin.set_route(ROUTE, allowed=False)
        await admin.set_route(ROUTE, allowed=True)
        await self._denied(*pending)
        await self._denied(*self.args)
        fresh = await _register(self.ledger, _query(self.scope, "fresh"))
        self.assertEqual(await self.link.stage(*fresh), "staged")
        self.assertEqual(await self.link.accept(*fresh), "accepted")

    async def test_sender_revocation_cancels_existing_handoff(self):
        _, admin, _ = await self._open()
        await self._accept()
        await _grant(admin, False)
        await self._denied(*self.args)
        await _grant(admin)
        await self._denied(*self.args)

    async def test_expiry_is_rechecked_on_retries_and_reads(self):
        await self._accept()
        with patch("agent_memory.retrieval.sqlite_census_delivery.time_ns",
                   return_value=time_ns() + 61_000_000_000):
            await self._denied(*self.args)

    async def test_cross_window_correction_invalidates_count_and_absence(self):
        await self._accept()
        await self._observe(2, END)
        await self._denied(*self.args)
        empty = await _register(self.ledger, _query(self.scope, "empty", "absence"))
        await self.link.stage(*empty)
        await self.link.accept(*empty)
        result = await self.link.read(*empty)
        self.assertEqual((result.kind, result.count), ("absence", 0))
        await self._observe(3, START)
        await self._denied(*empty)
        await self._denied(*self.args)

    async def test_erasure_after_staging_prevents_delivery(self):
        await self._stage()
        await self.backend.kernel.forget(ForgetRequest(
            self.scope, memory_ids=(self.event.event_id,), mode=ForgetMode.ERASE,
        ))
        await self._denied(*self.args)

    async def test_restored_inbox_requires_fresh_sender_and_route_grants(self):
        await self._accept()
        with closing(self.backend.repository._connect()) as source, closing(
            sqlite3.connect(self.home / "backup.db")
        ) as target:
            source.backup(target)
        restored, ledger, link = await self._open("backup.db")
        pins, streams = {}, {}
        for scope in (self.scope, MemoryScope(self.scope.tenant_id)):
            options = dict(authority_id="host", secret=b"x" * 32, actor="operator")
            stream = io.BytesIO()
            pins[scope] = await PurgeRestore(
                self.backend.repository, scope, **options
            ).export_stream(stream)
            streams[scope] = stream.getvalue()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="handoff-restore")
        await gate.begin(restored.repository)
        restored.kernel.restore_readiness = gate
        with self.assertRaises(RetentionError):
            await link.read(*self.args)
        for scope, body in streams.items():
            await gate.replay(
                PurgeRestore(restored.repository, scope, **options),
                io.BytesIO(body), reason="handoff recovery",
            )
        await gate.complete(restored.repository)
        with self.assertRaises(DENIED):
            await _register(ledger, _query(self.scope, "fresh"))
        await _grant(ledger)
        fresh = await _register(ledger, _query(self.scope, "fresh"))
        await self._denied(*fresh, link=link)
        await link.set_route(ROUTE, allowed=True)
        await self._denied(*self.args, link=link)
        self.assertEqual(await link.stage(*fresh), "staged")
        self.assertEqual(await link.accept(*fresh), "accepted")
        self.assertEqual((await link.read(*fresh)).count, 1)

    async def test_inbox_keeps_one_opaque_reference_not_a_copy_of_the_answer(self):
        await self._accept()
        summary = await self.link.read(*self.args)
        with closing(sqlite3.connect(self.home / "memory.db")) as db:
            self.assertEqual(
                [row[1] for row in db.execute("PRAGMA table_info(research_delivery_inbox)")],
                ["request_key", "binding", "accepted_ns"],
            )
            [(key, binding, accepted)] = db.execute(
                "SELECT request_key,binding,accepted_ns FROM research_delivery_inbox"
            ).fetchall()
            self.assertRegex(key, r"^[0-9a-f]{64}$")
            self.assertEqual(binding, summary.proof_sha256)
            self.assertGreater(accepted, 0)
        # A grant to receive aggregates cannot be used to register source reads.
        with self.assertRaises(PermissionError):
            await self.ledger.prepare(
                replace(_query(self.scope, "recipient"), actor=ROUTE.recipient),
                actor=ROUTE.recipient, purpose=ROUTE.purpose,
            )

    async def test_route_grant_is_scoped_to_the_exact_census_policy(self):
        await self._accept()
        self.backend.policies[ROUTE.domain] = replace(POLICY, max_rows=5)
        await _grant(self.ledger)
        fresh = await _register(self.ledger, _query(self.scope, "new-policy"))
        await self._denied(*fresh)
        await self.link.set_route(ROUTE, allowed=True)
        self.assertEqual(await self.link.stage(*fresh), "staged")
        await self._denied(*self.args)

    async def test_unknown_domain_and_blank_role_cannot_be_granted(self):
        with self.assertRaises(ValueError):
            replace(ROUTE, role="  ")
        with self.assertRaises(ValueError):
            replace(ROUTE, recipient=ROUTE.sender)
        unknown = replace(ROUTE, domain="unknown")
        with self.assertRaises(ValueError):
            await self.link.set_route(unknown, allowed=True)
        await self._denied(*self.args[:2], unknown)

    async def test_pin_change_rolls_back_inbox_acceptance(self):
        await self._stage()
        pins = {}
        for scope in (self.scope, MemoryScope(self.scope.tenant_id)):
            operator = PurgeRestore(
                self.backend.repository, scope, authority_id="host",
                secret=b"x" * 32, actor="operator",
            )
            stream = io.BytesIO()
            pins[scope] = await operator.export_stream(stream)
            stream.seek(0)
            await RestoreReadiness(lambda: pins).replay(operator, stream, reason="offline test")
        gate = RestoreReadiness(lambda: pins)
        self.backend.kernel.restore_readiness = gate
        transition = self.link._transition
        original = dict(pins)

        def change_manifest(*args):
            result = transition(*args)
            pins.clear()
            return result

        with patch.object(self.link, "_transition", change_manifest):
            with self.assertRaisesRegex(RetentionError, "purge_restore_pin_unavailable"):
                await self.link.accept(*self.args)
        pins.update(original)
        with self.assertRaises(PermissionError):
            await self.link.read(*self.args)
        self.assertEqual(await self.link.accept(*self.args), "accepted")
