"""Native closed-world reads must survive only unchanged visible census ranges."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_research import (
    EvidenceRequirement,
    EvidenceResearchLoop,
    EvidenceUse,
    QueryContract,
    ReaderAssessment,
)
from agent_memory.retrieval.evidence_research_adapters import (
    SQLiteCensusPolicy,
    SQLiteResearchBackend,
)
from agent_memory.retrieval.evidence_research_contracts import CallAllowance


class CensusEpochDeliveryTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "memory.db"
        self.scope = MemoryScope("census", user_id="alice", session_id="one")
        self.memory = await self.enterAsyncContext(AgentMemory.local(self.path, scope=self.scope))
        self.backend = SQLiteResearchBackend.from_memory(
            self.memory, census_policies=(SQLiteCensusPolicy("projects", "project"),)
        )
        await self.backend.enable_census_epochs(self.scope)

    async def _read(self, change=None, *, kind="absence"):
        req = EvidenceRequirement("rows", "projects", kind, ("native", "census"), "projects")
        contract = QueryContract(MemoryQuery(self.scope, "count", token_budget=2048), (req,))
        completed = []

        async def reader(contract, records, allowance):
            return ReaderAssessment("", (EvidenceUse("rows", tuple(r.key for r in records)),))

        async def sink(decision):
            if decision.action == "research_delivery_candidate":
                if change is not None:
                    await change()
                completed.append(decision.action)

        loop = EvidenceResearchLoop(self.backend, reader, decision_sink=sink)
        result = await loop.answer(contract)
        # Callback exceptions are converted to partial results. Verify the window was reached.
        self.assertEqual(completed, ["research_delivery_candidate"])
        self.assertEqual(result.model_calls, 0)
        return result

    def _insert(self, *, session="one", event_type="project", erase=False):
        async def change():
            scope = replace(self.scope, session_id=session)
            async with AgentMemory.local(self.path, scope=scope) as writer:
                saved = await writer.remember("Orion", event_type=event_type)
                if erase:
                    erased = await writer.forget(memory_ids=(saved.event_id,), erase=True)
                    self.assertEqual(erased.affected_events, 1)

        return change

    def _assert_stale(self, result):
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.reason, "coverage_changed_before_delivery")
        self.assertIsNone(result.answer)
        self.assertEqual((result.evidence, result.coverage_receipts), ((), ()))
        self.assertFalse(any(e.stage == "delivery" for e in result.events))

    def _assert_empty(self, result):
        self.assertEqual(result.status, "answered")
        self.assertEqual(result.answer, "rows: No recorded rows in projects.")
        self.assertEqual(len(result.coverage_receipts), 1)
        self.assertEqual(result.coverage_receipts[0].source_versions, ())

    async def test_unchanged_empty_range(self):
        self._assert_empty(await self._read())

    async def test_first_visible_write_blocks_absence(self):
        self._assert_stale(await self._read(self._insert()))

    async def test_insert_then_erase_invalidates_only_the_old_receipt(self):
        self._assert_stale(await self._read(self._insert(erase=True)))
        self._assert_empty(await self._read())

    async def test_shared_parent_insert_then_erase_blocks_child_absence(self):
        self._assert_stale(await self._read(self._insert(session=None, erase=True)))

    async def test_sibling_session_does_not_invalidate_absence(self):
        self._assert_empty(await self._read(self._insert(session="two")))

    async def test_unregistered_event_type_does_not_invalidate_absence(self):
        self._assert_empty(await self._read(self._insert(event_type="note")))

    async def test_nonempty_census_detects_content_changed_then_restored(self):
        saved = await self.memory.remember("Orion", event_type="project")

        async def change():
            # Keep the ID, occurrence time and final text identical to the original census.
            with closing(sqlite3.connect(self.path)) as db, db:
                for value in ("Changed", "Orion"):
                    cursor = db.execute(
                        "UPDATE events SET content=? WHERE id=?", (value, saved.event_id)
                    )
                    self.assertEqual(cursor.rowcount, 1)

        self._assert_stale(await self._read(change, kind="enumeration"))
        fresh = await self._read(kind="enumeration")
        self.assertEqual(fresh.status, "answered")
        self.assertEqual(fresh.answer, "rows: 1 recorded rows in projects.")
        self.assertEqual([r.source_id for r in fresh.evidence], [saved.event_id])

    async def test_missing_registration_and_trigger_must_not_certify_absence(self):
        async def remove_row():
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute(
                    "DELETE FROM research_census_epochs WHERE partition_key=?",
                    (self.scope.partition_key(),),
                )

        self._assert_stale(await self._read(remove_row))
        await self.backend.enable_census_epochs(self.scope)

        async def remove_trigger():
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("DROP TRIGGER research_census_DELETE_OLD")

        self._assert_stale(await self._read(remove_trigger))

        async def repair_after_gap():
            # Simulate an installation gap repaired by another initializer.
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("DROP TRIGGER research_census_INSERT_NEW")
            await self.backend.enable_census_epochs(self.scope)

        await self.backend.enable_census_epochs(self.scope)
        self._assert_stale(await self._read(repair_after_gap))
        self._assert_empty(await self._read())

    async def test_uncommitted_move_and_re_registration_preserve_receipts(self):
        saved = await self.memory.remember("Orion", event_type="note")

        async def change():
            with closing(sqlite3.connect(self.path)) as db:
                db.execute("UPDATE events SET event_type='project' WHERE id=?", (saved.event_id,))
                db.rollback()
            await self.backend.enable_census_epochs(self.scope)

        self._assert_empty(await self._read(change))

    async def test_registered_type_move_updates_both_ranges_and_survives_reopen(self):
        backend = SQLiteResearchBackend.from_memory(
            self.memory, census_policies=(
                SQLiteCensusPolicy("projects", "project"), SQLiteCensusPolicy("notes", "note"),
            ),
        )
        await backend.enable_census_epochs(self.scope)
        saved = await self.memory.remember("Orion", event_type="project")
        with closing(sqlite3.connect(self.path)) as db:
            def counts():
                return dict(db.execute(
                    "SELECT event_type, epoch FROM research_census_epochs WHERE partition_key=?",
                    (self.scope.partition_key(),),
                ))

            self.assertEqual(counts(), {"project": 1, "note": 0})
            with db:
                db.execute("UPDATE events SET content=content WHERE id=?", (saved.event_id,))
                db.execute("UPDATE events SET event_type='note' WHERE id=?", (saved.event_id,))
            self.assertEqual(counts(), {"project": 2, "note": 1})
            with db:
                db.execute("UPDATE events SET archived_at=occurred_at WHERE id=?", (saved.event_id,))
            async with AgentMemory.local(self.path, scope=self.scope) as restarted:
                fresh = SQLiteResearchBackend.from_memory(
                    restarted, census_policies=tuple(backend.policies.values()),
                )
                await fresh.enable_census_epochs(self.scope)
            self.assertEqual(counts(), {"project": 2, "note": 2})

    async def test_sparse_visible_parent_and_bound_scope(self):
        self.scope = replace(self.scope, agent_id="a", workspace_id="w")
        with self.assertRaisesRegex(ValueError, "bound_scope"):
            await self.backend.enable_census_epochs(self.scope)
        child = await self.enterAsyncContext(AgentMemory.local(self.path, scope=self.scope))
        self.backend = SQLiteResearchBackend.from_memory(
            child, census_policies=(SQLiteCensusPolicy("projects", "project"),)
        )
        await self.backend.enable_census_epochs(self.scope)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM research_census_epochs").fetchone()[0],
                             16)

        async def change():
            parent = MemoryScope("census", workspace_id="w")
            async with AgentMemory.local(self.path, scope=parent) as writer:
                saved = await writer.remember("Orion", event_type="project")
                await writer.forget(memory_ids=(saved.event_id,), erase=True)

        self._assert_stale(await self._read(change))


class CensusSetupTests(IsolatedAsyncioTestCase):
    async def test_failed_setup_cannot_fall_back_to_versionless_receipts(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "incompatible.db"
        scope = MemoryScope("census")
        async with AgentMemory.local(path, scope=scope) as memory:
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(
                    "CREATE TRIGGER research_census_INSERT_NEW AFTER INSERT ON events "
                    "BEGIN SELECT 1; END"
                )
            backend = SQLiteResearchBackend.from_memory(
                memory, census_policies=(SQLiteCensusPolicy("projects", "project"),)
            )
            with self.assertRaisesRegex(ValueError, "trigger_definition_mismatch"):
                await backend.enable_census_epochs(scope)
            req = EvidenceRequirement("rows", "projects", "absence", ("census",), "projects")
            contract = QueryContract(MemoryQuery(scope, "count"), (req,))
            budget = CallAllowance("call", 1000, 64, 0, 1000)
            batch = await backend.search(contract, req, "census", budget)
            self.assertEqual(batch.partial_reason, "census_versions_unavailable")
            self.assertFalse(batch.receipts)

    async def test_ordinary_backend_does_not_install_tracking(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "ordinary.db"
        scope = MemoryScope("census")
        async with AgentMemory.local(path, scope=scope) as memory:
            with self.assertRaisesRegex(ValueError, "policies"):
                await SQLiteResearchBackend.from_memory(memory).enable_census_epochs(scope)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(
                    db.execute("SELECT name FROM sqlite_master WHERE name GLOB 'research_census_*'")
                    .fetchall(),
                    [],
                )
