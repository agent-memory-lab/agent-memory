"""Durable delivery decisions for a host-registered SQLite census."""

import asyncio
import multiprocessing
import os
import sqlite3
from contextlib import AsyncExitStack, closing
from dataclasses import FrozenInstanceError, fields, replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_research import EvidenceRequirement, QueryContract
from agent_memory.retrieval.evidence_research_adapters import (
    SQLiteCensusPolicy,
    SQLiteCensusWindow,
    SQLiteResearchBackend,
)
from agent_memory.retrieval.sqlite_census_delivery import SQLiteCensusDelivery

START = datetime(2025, 8, 1, tzinfo=UTC)
END = datetime(2025, 9, 1, tzinfo=UTC)


def _interrupt_registration(path, ticket, contract, before_commit):
    """Exit after the guarded UPDATE or after durability but before acknowledging."""
    class CrashBeforeCommit(SQLiteCensusDelivery):
        def _commit(self, *args):
            status = super()._commit(*args)
            if status == "accepted":
                os._exit(41)
            raise AssertionError(status)

    async def child():
        async with AgentMemory.local(path, scope=contract.query.scope) as memory:
            policy = SQLiteCensusPolicy(
                "aug", "project", window=SQLiteCensusWindow(START, END), current_revisions=True,
            )
            backend = SQLiteResearchBackend.from_memory(memory, census_policies=(policy,))
            await backend.enable_census_epochs(memory.scope)
            ledger = (CrashBeforeCommit if before_commit else SQLiteCensusDelivery)(backend)
            status = await ledger.commit(ticket, contract, actor="Lin", purpose="audit")
            if status == "accepted":
                os._exit(42)
            raise AssertionError(status)

    asyncio.run(child())


class CensusDeliveryTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.handles = await self.enterAsyncContext(AsyncExitStack())
        self.scope = MemoryScope("delivery", user_id="alice", session_id="one")
        self.contract = QueryContract(
            MemoryQuery(self.scope, "projects", request_id="r1"),
            (EvidenceRequirement("rows", "project", "enumeration", ("census",), "aug"),),
            actor="Lin",
        )
        self.backend, self.ledger = await self._open()
        await self._grant(self.ledger)
        await self._observe(self.backend, 1, START)

    async def _open(self, name="memory.db"):
        memory = await self.handles.enter_async_context(
            AgentMemory.local(self.home / name, scope=self.scope)
        )
        policy = SQLiteCensusPolicy(
            "aug", "project", window=SQLiteCensusWindow(START, END), current_revisions=True,
        )
        backend = SQLiteResearchBackend.from_memory(memory, census_policies=(policy,))
        await backend.enable_census_epochs(memory.scope)
        return backend, SQLiteCensusDelivery(backend)

    async def _grant(self, ledger, *, actor="Lin", purpose="audit", allowed=True):
        await ledger.set_access(actor=actor, purpose=purpose, domain="aug", allowed=allowed)

    async def _observe(self, backend, revision, when):
        observation = await backend.observe_census_revision(
            "aug", source_id="job1", revision=revision, content="Orion project",
            occurred_at=when, actor="host",
        )
        self.assertFalse(observation.duplicate)

    def _query(self, **changes):
        return replace(self.contract, query=replace(self.contract.query, **changes))

    async def _prepare(self, contract=None, *, ledger=None, actor="Lin", purpose="audit"):
        return await (ledger or self.ledger).prepare(
            contract or self.contract, actor=actor, purpose=purpose, ttl_seconds=60,
        )

    async def _commit(self, ticket, contract=None, *, ledger=None, actor="Lin", purpose="audit"):
        return await (ledger or self.ledger).commit(
            ticket, contract or self.contract, actor=actor, purpose=purpose,
        )

    def _assert_denied(self, status):
        self.assertIsInstance(status, str)
        self.assertTrue(status.strip())
        self.assertNotIn(status, ("accepted", "already_registered"))

    async def test_no_grant_or_invalid_ticket_does_not_read_content(self):
        _, fresh = await self._open("fresh.db")
        with self.assertRaisesRegex(PermissionError, "census_decision_unavailable"):
            await self._prepare(ledger=fresh)
        ticket = await self._prepare()
        with patch.object(self.backend, "_census_snapshot", side_effect=AssertionError):
            self.assertEqual(
                await self._commit(replace(ticket, result_sha256="0" * 64)), "invalid_ticket",
            )

    async def test_ticket_is_immutable_and_contains_no_result_body(self):
        ticket = await self._prepare()
        self.assertEqual(
            {f.name for f in fields(ticket)}, {"attempt_id", "store_id", "result_sha256"}
        )
        self.assertTrue(ticket.attempt_id)
        self.assertTrue(ticket.store_id)
        self.assertRegex(ticket.result_sha256, r"^[0-9a-f]{64}$")
        with self.assertRaises(FrozenInstanceError):
            ticket.result_sha256 = "0" * 64

    async def test_two_independent_backends_register_one_decision(self):
        _, other = await self._open()
        for i in range(100):
            contract = self._query(request_id=f"race-{i}")
            first, second = await asyncio.gather(
                self._prepare(contract), self._prepare(contract, ledger=other),
            )
            self.assertEqual(first, second)
            ready = asyncio.Barrier(2)

            async def race(ledger, gate=ready, ticket=first, query=contract):
                await gate.wait()
                return await self._commit(ticket, query, ledger=ledger)

            statuses = await asyncio.gather(race(self.ledger), race(other))
            self.assertCountEqual(statuses, ("accepted", "already_registered"))
        with closing(sqlite3.connect(self.home / "memory.db")) as db:
            counts = db.execute(
                "SELECT count(*), count(registered_ns), count(distinct request_key) "
                "FROM research_delivery_attempts"
            ).fetchone()
            self.assertEqual(counts, (100, 100, 100))
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    async def test_prepare_and_registration_survive_separate_reopens(self):
        ticket = await self._prepare()
        await self.handles.aclose()
        _, reopened = await self._open()
        self.assertEqual(await self._commit(ticket, ledger=reopened), "accepted")
        await self.handles.aclose()
        _, restarted = await self._open()
        self.assertEqual(await self._commit(ticket, ledger=restarted), "already_registered")

    async def test_unauthorized_prepare_does_not_claim_request_id(self):
        with self.assertRaises((ValueError, PermissionError)):
            await self._prepare(purpose="export")
        with self.assertRaises((ValueError, PermissionError)):
            await self._prepare(actor="Kai")
        self.assertEqual(await self._commit(await self._prepare()), "accepted")

    async def test_same_request_id_cannot_be_prepared_for_different_query(self):
        ticket = await self._prepare()
        changed = self._query(text="projects in a different report")
        with self.assertRaises((ValueError, PermissionError)):
            await self._prepare(changed)
        self.assertEqual(await self._commit(ticket), "accepted")
        with self.assertRaises((ValueError, PermissionError)):
            await self._prepare(changed)

    async def test_commit_binds_query_request_actor_and_purpose(self):
        # Both alternatives have a grant. They still cannot reuse Lin's audit ticket.
        await self._grant(self.ledger, actor="Kai")
        await self._grant(self.ledger, purpose="export")
        ticket = await self._prepare()
        for options in (
            {"contract": self._query(text="other projects")},
            {"contract": self._query(request_id="r2")},
            {"actor": "Kai"},
            {"actor": "Kai", "contract": replace(self.contract, actor="Kai")},
            {"purpose": "export"},
        ):
            with self.subTest(options=options):
                self._assert_denied(await self._commit(ticket, **options))
        self.assertEqual(await self._commit(ticket), "accepted")
        self._assert_denied(await self._commit(ticket, purpose="export"))

    async def test_mismatched_ticket_digest_cannot_claim_or_replay_decision(self):
        ticket = await self._prepare()
        first = "1" if ticket.result_sha256[0] == "0" else "0"
        altered = replace(ticket, result_sha256=first + ticket.result_sha256[1:])
        self._assert_denied(await self._commit(altered))
        self.assertEqual(await self._commit(ticket), "accepted")
        self._assert_denied(await self._commit(altered))
        self.assertEqual(await self._commit(ticket), "already_registered")

    async def test_same_scope_and_request_in_a_different_database(self):
        backend, other = await self._open("other.db")
        await self._grant(other)
        await self._observe(backend, 1, START)
        here = await self._prepare()
        there = await self._prepare(ledger=other)
        self.assertNotEqual(here.store_id, there.store_id)
        self._assert_denied(await self._commit(here, ledger=other))
        self._assert_denied(await self._commit(there))
        self._assert_denied(await self._commit(replace(here, store_id=there.store_id)))
        self.assertEqual(await self._commit(here), "accepted")
        self.assertEqual(await self._commit(there, ledger=other), "accepted")

    async def test_revocation_blocks_pending_ticket_and_new_preparations(self):
        ticket = await self._prepare()
        _, admin = await self._open()
        await self._grant(admin, allowed=False)
        self._assert_denied(await self._commit(ticket))
        with self.assertRaises((ValueError, PermissionError)):
            await self._prepare(self._query(request_id="r2"))

    async def test_restoring_access_does_not_restore_old_ticket(self):
        ticket = await self._prepare()
        _, admin = await self._open()
        # No commit attempt during the denied interval can mark this ticket stale.
        await self._grant(admin, allowed=False)
        await self._grant(admin)
        self._assert_denied(await self._commit(ticket))
        fresh = self._query(request_id="r2")
        self.assertEqual(await self._commit(await self._prepare(fresh), fresh), "accepted")

    async def test_cross_window_correction_invalidates_count_and_empty_range(self):
        inside = await self._prepare()
        writer, _ = await self._open()
        await self._observe(writer, 2, END)
        self._assert_denied(await self._commit(inside))
        fresh = self._query(request_id="r2")
        empty = await self._prepare(fresh)
        await self._observe(writer, 3, START)
        self._assert_denied(await self._commit(empty, fresh))

    async def test_same_count_and_content_after_round_trip_still_need_new_ticket(self):
        original = await self._prepare()
        writer, _ = await self._open()
        await self._observe(writer, 2, END)
        await self._observe(writer, 3, START)
        self._assert_denied(await self._commit(original))
        fresh = self._query(request_id="r2")
        self.assertEqual(await self._commit(await self._prepare(fresh), fresh), "accepted")

    async def test_preparation_is_idempotent_without_extending_the_deadline(self):
        clock = "agent_memory.retrieval.sqlite_census_delivery.time_ns"
        start = 1_800_000_000_000_000_000
        with patch(clock, return_value=start):
            ticket = await self._prepare()
        with patch(clock, return_value=start - 1):
            self.assertEqual(await self._commit(ticket), "expired")
        with patch(clock, return_value=start + 60_000_000_000 - 1):
            self.assertEqual(ticket, await self._prepare())
            self.assertEqual(await self._commit(ticket), "accepted")
        with patch(clock, return_value=start + 60_000_000_000):
            self.assertEqual(await self._commit(ticket), "expired")
            with self.assertRaises(ValueError):
                await self._prepare()

    async def test_empty_proof_is_invalidated_by_a_new_visible_revision(self):
        await self._observe(self.backend, 2, END)
        req = replace(self.contract.requirements[0], kind="absence")
        empty = replace(self.contract, requirements=(req,))
        ticket = await self._prepare(empty)
        await self._observe(self.backend, 3, START)
        self._assert_denied(await self._commit(ticket, empty))
        with self.assertRaises(PermissionError):
            await self._prepare(replace(empty, query=self._query(request_id="r2").query))

    async def test_policy_change_cannot_inherit_old_access_or_reuse_old_ticket(self):
        ticket = await self._prepare()
        _, other = await self._open()
        other.backend.policies["aug"] = replace(other.backend.policies["aug"], max_rows=2)
        with self.assertRaises(PermissionError):
            await self._prepare(self._query(request_id="r2"), ledger=other)
        await self._grant(other)
        self._assert_denied(await self._commit(ticket, ledger=other))
        self._assert_denied(await self._commit(ticket))

    async def test_registration_never_persists_query_answer_or_identity_text(self):
        ticket = await self._prepare()
        self.assertEqual(await self._commit(ticket), "accepted")
        with closing(sqlite3.connect(self.home / "memory.db")) as db:
            for table in ("research_delivery_attempts", "research_delivery_access"):
                rows = db.execute(f"SELECT * FROM {table}").fetchall()
                self.assertEqual(len(rows), 1)
                for text in ("Orion", "Lin", "projects", "alice", "recorded rows", "audit"):
                    self.assertNotIn(text, repr(rows))

    async def test_process_loss_before_commit_and_after_commit_before_acknowledgment(self):
        for before, code, retry in ((True, 41, "accepted"), (False, 42, "already_registered")):
            contract = self._query(request_id=f"crash-{code}")
            ticket = await self._prepare(contract)
            worker = multiprocessing.get_context("spawn").Process(
                target=_interrupt_registration,
                args=(self.home / "memory.db", ticket, contract, before),
            )
            worker.start()
            try:
                await asyncio.to_thread(worker.join, 30)
                self.assertEqual(worker.exitcode, code)
            finally:
                if worker.is_alive():
                    worker.terminate()
                    worker.join()
                worker.close()
            self.assertEqual(await self._commit(ticket, contract), retry)
            self.assertEqual(await self._commit(ticket, contract), "already_registered")
