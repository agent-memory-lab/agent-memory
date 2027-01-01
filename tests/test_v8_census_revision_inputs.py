"""Source revision identity, publication and replay through native SQLite APIs."""

import asyncio
import sqlite3
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_research import (
    CallAllowance,
    EvidenceRequirement,
    QueryContract,
)
from agent_memory.retrieval.evidence_research_adapters import (
    SQLiteCensusPolicy,
    SQLiteCensusWindow,
    SQLiteResearchBackend,
)

AUG = datetime(2025, 8, 1, tzinfo=UTC)
SEP = datetime(2025, 9, 1, tzinfo=UTC)
OCT = datetime(2025, 10, 1, tzinfo=UTC)


class RevisionInputTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "revision.db"
        self.scope = MemoryScope("revision", session_id="one")
        self.sessions = await self.enterAsyncContext(AsyncExitStack())
        self.memory, self.backend = await self._open()

    async def _open(self):
        memory = await self.sessions.enter_async_context(
            AgentMemory.local(self.path, scope=self.scope)
        )
        policies = tuple(
            SQLiteCensusPolicy(
                name, "project", window=SQLiteCensusWindow(start, end), current_revisions=True
            )
            for name, start, end in (("aug", AUG, SEP), ("sep", SEP, OCT))
        )
        backend = SQLiteResearchBackend.from_memory(memory, census_policies=policies)
        await backend.enable_census_epochs(memory.scope)
        return memory, backend

    async def _write(self, revision=1, *, backend=None, domain="aug", content="Orion",
                     occurred_at=AUG, actor="host"):
        return await (backend or self.backend).observe_census_revision(
            domain, source_id="job1", revision=revision, content=content,
            occurred_at=occurred_at, actor=actor,
        )

    async def _ids(self, domain="aug"):
        req = EvidenceRequirement("rows", "projects", "enumeration", ("census",), domain)
        contract = QueryContract(MemoryQuery(self.scope, "count"), (req,))
        batch = await self.backend.search(
            contract, req, "census", CallAllowance("read", 2048, 512, 0, 5000)
        )
        self.assertIsNone(batch.partial_reason)
        self.assertEqual(len(batch.receipts), 1)
        return [key for key, _ in batch.receipts[0].source_versions]

    async def test_equivalent_time_is_a_replay_even_across_local_date_boundary(self):
        first = await self._write()
        self.assertFalse(first.duplicate)
        for stamp in (AUG, AUG.astimezone(timezone(timedelta(hours=-7)))):
            replay = await self._write(occurred_at=stamp)
            self.assertTrue(replay.duplicate)
            self.assertEqual(replay.event_id, first.event_id)
        self.assertEqual(await self._ids(), [first.event_id])

    async def test_revision_identity_binds_body_instant_and_actor(self):
        first = await self._write()
        for change in ({"content": "Violet"}, {"actor": "other"},
                       {"occurred_at": AUG + timedelta(microseconds=1)}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                await self._write(**change)
        self.assertEqual(await self._ids(), [first.event_id])

    async def test_rejected_gap_or_wrong_owner_does_not_advance_head(self):
        with self.assertRaises(ValueError):
            await self._write(2)
        first = await self._write()
        with self.assertRaises(ValueError):
            await self._write(3)
        with self.assertRaises(ValueError):
            await self._write(2, actor="other")
        self.assertEqual(await self._ids(), [first.event_id])
        second = await self._write(2, content="Violet")
        self.assertNotEqual(second.event_id, first.event_id)
        self.assertEqual(await self._ids(), [second.event_id])

    async def test_revision_moves_between_half_open_windows(self):
        first = await self._write()
        self.assertEqual(await self._ids(), [first.event_id])
        second = await self._write(2, domain="sep", occurred_at=SEP)
        self.assertEqual(await self._ids(), [])
        self.assertEqual(await self._ids("sep"), [second.event_id])
        old = await self._write()
        self.assertTrue(old.duplicate)
        self.assertEqual(old.event_id, first.event_id)
        self.assertEqual(await self._ids(), [])
        self.assertEqual(await self._ids("sep"), [second.event_id])
        third = await self._write(3, occurred_at=SEP - timedelta(microseconds=1))
        self.assertEqual(await self._ids(), [third.event_id])
        self.assertEqual(await self._ids("sep"), [])

    async def test_two_instances_publish_one_identical_revision(self):
        _, other = await self._open()
        a, b = await asyncio.gather(self._write(), self._write(backend=other))
        self.assertEqual(a.event_id, b.event_id)
        self.assertEqual(sorted([a.duplicate, b.duplicate]), [False, True])
        self.assertEqual(await self._ids(), [a.event_id])

    async def test_two_instances_racing_different_bodies_with_same_revision(self):
        await self._write()
        _, other = await self._open()
        bodies = ("Violet", "Amber")
        results = await asyncio.gather(
            self._write(2, content=bodies[0]), self._write(2, backend=other, content=bodies[1]),
            return_exceptions=True,
        )
        self.assertEqual(sum(isinstance(r, ValueError) for r in results), 1)
        accepted = [i for i, r in enumerate(results) if not isinstance(r, BaseException)]
        self.assertEqual(len(accepted), 1, results)
        winner = accepted[0]
        self.assertFalse(results[winner].duplicate)
        self.assertEqual(await self._ids(), [results[winner].event_id])
        replay = await self._write(2, content=bodies[winner])
        self.assertTrue(replay.duplicate)
        self.assertEqual(replay.event_id, results[winner].event_id)

    async def test_failed_publication_rolls_back_source_and_head(self):
        first = await self._write()
        connect = sqlite3.connect
        failures = []

        class FailCommit(sqlite3.Connection):
            def commit(self):
                if self.total_changes and self.in_transaction:
                    failures.append(self.total_changes)
                    raise ValueError("injected failure before commit")
                super().commit()

            def __exit__(self, exc_type, exc, tb):
                if exc_type is None:
                    try:
                        self.commit()
                    except ValueError:
                        self.rollback()
                        raise
                return super().__exit__(exc_type, exc, tb)

        def failing_connect(*args, **kwargs):
            return connect(*args, factory=FailCommit, **kwargs)

        with patch("sqlite3.connect", failing_connect), self.assertRaises(ValueError):
            await self._write(2, content="Violet")
        self.assertTrue(failures)
        self.assertEqual(await self._ids(), [first.event_id])
        second = await self._write(2, content="Amber")
        self.assertFalse(second.duplicate)
        self.assertEqual(await self._ids(), [second.event_id])

    async def test_reopen_keeps_identity_and_erasure_blocks_replay(self):
        first = await self._write()
        await self.sessions.aclose()
        self.memory, self.backend = await self._open()
        replay = await self._write()
        self.assertTrue(replay.duplicate)
        self.assertEqual(replay.event_id, first.event_id)
        erased = await self.memory.forget(memory_ids=(first.event_id,), erase=True)
        self.assertEqual(erased.affected_events, 1)
        await self.sessions.aclose()
        self.memory, self.backend = await self._open()
        with self.assertRaises(ValueError):
            await self._write()
