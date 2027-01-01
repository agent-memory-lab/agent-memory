"""Bounded native censuses: isolate reader inputs and select current revisions first."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryEvent, MemoryQuery
from agent_memory.retrieval.evidence_research import (
    EvidenceRequirement,
    EvidenceResearchLoop,
    EvidenceUse,
    QueryContract,
    ReaderAssessment,
)
from agent_memory.retrieval.evidence_research_adapters import (
    SQLiteCensusPolicy,
    SQLiteCensusWindow,
    SQLiteResearchBackend,
)

LOCAL = timezone(timedelta(hours=8))
START = datetime(2025, 8, 1, tzinfo=LOCAL)
END = datetime(2025, 9, 1, tzinfo=LOCAL)
TICK = timedelta(microseconds=1)


class CensusWindowTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        self.path = home / "memory.db"
        self.scope = MemoryScope("window", user_id="alice", session_id="one")
        self.memory = await self.enterAsyncContext(
            AgentMemory.local(self.path, scope=self.scope)
        )

    async def _backend(self, *, revisions=True, enable=True, max_rows=100):
        policy = SQLiteCensusPolicy(
            "aug", "project", max_rows=max_rows, window=SQLiteCensusWindow(START, END),
            current_revisions=revisions,
        )
        backend = SQLiteResearchBackend.from_memory(self.memory, census_policies=(policy,))
        if enable:
            await backend.enable_census_epochs(self.scope)
        return backend

    async def _raw(self, content, when, event_type="project"):
        return await self.memory.provider.ingest_event(
            MemoryEvent(self.scope, event_type, content, occurred_at=when)
        )

    async def _observe(self, backend, revision, when, content, source="job1"):
        return await backend.observe_census_revision(
            "aug", source_id=source, revision=revision, content=content,
            occurred_at=when, actor="host",
        )

    async def _read(self, backend, *, kind="enumeration", change=None, extra=(),
                    routes=("census",), domain="aug"):
        req = EvidenceRequirement("rows", "project", kind, routes, domain)
        query = MemoryQuery(self.scope, "project", token_budget=2048)
        contract = QueryContract(query, (req, *extra))
        self.inputs = []
        self.changes = []

        async def reader(contract, records, allowance):
            self.inputs.append(tuple((r.source_id, r.text) for r in records))
            use = EvidenceUse("rows", tuple(r.key for r in records))
            return ReaderAssessment("999 rows", (use,))

        async def sink(decision):
            if change is not None and decision.action == "research_delivery_candidate":
                self.changes.append(await change())

        loop = EvidenceResearchLoop(backend, reader, decision_sink=sink)
        result = await loop.answer(contract)
        # The question and every out-of-window record share a keyword.
        # Even a later filtered answer cannot undo an earlier native read.
        self.assertFalse(any(e.stage in ("retrieve_native", "retrieve_semantic")
                             for e in result.events))
        self.assertEqual(result.model_calls, 0)
        return result

    def _assert_complete(self, result, expected, *, absence=False):
        self.assertEqual(result.status, "answered", result.reason)
        if absence:
            self.assertEqual(expected, {})
            self.assertEqual(result.answer, "rows: No recorded rows in aug.")
        else:
            self.assertEqual(result.answer, f"rows: {len(expected)} recorded rows in aug.")
        self.assertTrue(self.inputs)
        for records in self.inputs:
            self.assertCountEqual(records, expected.items())
        self.assertCountEqual(((r.source_id, r.text) for r in result.evidence), expected.items())
        self.assertEqual(len(result.coverage_receipts), 1)
        receipt = result.coverage_receipts[0]
        self.assertCountEqual((source for source, _ in receipt.source_versions), expected)
        self.assertCountEqual(receipt.evidence_keys, (r.key for r in result.evidence))

    def _assert_blocked(self, result):
        self.assertEqual(result.status, "partial")
        self.assertEqual((result.answer, result.evidence, result.coverage_receipts), (None, (), ()))
        self.assertFalse(any(e.stage == "delivery" for e in result.events))

    async def test_window_requires_two_aware_increasing_instants(self):
        for start, end in (
            (START.replace(tzinfo=None), END), (START, END.replace(tzinfo=None)),
            (START, START.astimezone(UTC)), (END, START),
        ):
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                SQLiteCensusWindow(start, end)

    async def test_native_window_is_half_open_in_utc_before_row_budget_and_reader(self):
        backend = await self._backend(revisions=False, max_rows=2)
        await self._raw("project too early", START - TICK)
        left = await self._raw("project start", START.astimezone(UTC))
        right = await self._raw("project last instant", (END - TICK).astimezone(UTC))
        await self._raw("project too late", END)
        await self._raw("project unrelated type", START, event_type="note")
        self._assert_complete(await self._read(backend), {
            left.event_id: "project start", right.event_id: "project last instant",
        })

    async def test_native_absence_cannot_expose_outside_rows(self):
        backend = await self._backend(revisions=False)
        await self._raw("project before", START - TICK)
        await self._raw("project after", END)
        self._assert_complete(await self._read(backend, kind="absence"), {}, absence=True)

    async def test_latest_revision_moves_out_and_back_before_window_filter(self):
        backend = await self._backend()
        await self._observe(backend, 1, START, "project old")
        await self._observe(backend, 2, END, "project outside")
        self._assert_complete(await self._read(backend, kind="absence"), {}, absence=True)
        current = await self._observe(backend, 3, END - TICK, "project corrected")
        self._assert_complete(await self._read(backend), {current.event_id: "project corrected"})

    async def test_replay_and_distinct_business_keys_with_equal_text(self):
        backend = await self._backend()
        await self._observe(backend, 1, START, "project original")
        current = await self._observe(backend, 2, START, "project shared")
        replay = await self._observe(backend, 2, START, "project shared")
        other = await self._observe(backend, 1, START, "project shared", source="job2")
        self.assertFalse(current.duplicate)
        self.assertTrue(replay.duplicate)
        self.assertEqual(replay.event_id, current.event_id)
        self.assertNotEqual(other.event_id, current.event_id)
        self._assert_complete(await self._read(backend), {
            current.event_id: "project shared", other.event_id: "project shared",
        })

    async def test_correction_outside_window_invalidates_pending_count(self):
        backend = await self._backend()
        old = await self._observe(backend, 1, START, "project inside")
        result = await self._read(
            backend, change=lambda: self._observe(backend, 2, END, "project moved"),
        )
        self.assertEqual(len(self.changes), 1)
        self.assertFalse(self.changes[0].duplicate)
        self.assertIn(((old.event_id, "project inside"),), self.inputs)
        self._assert_blocked(result)
        self._assert_complete(await self._read(backend, kind="absence"), {}, absence=True)

    async def test_correction_into_window_invalidates_pending_absence(self):
        backend = await self._backend()
        await self._observe(backend, 1, END, "project outside")
        result = await self._read(
            backend, kind="absence",
            change=lambda: self._observe(backend, 2, START, "project moved in"),
        )
        self.assertEqual(len(self.changes), 1)
        current = self.changes[0]
        self.assertFalse(current.duplicate)
        self.assertTrue(self.inputs)
        self.assertFalse(any(self.inputs))
        self._assert_blocked(result)
        self._assert_complete(await self._read(backend), {current.event_id: "project moved in"})

    async def test_window_cannot_issue_an_unversioned_empty_receipt(self):
        for revisions in (False, True):
            with self.subTest(revisions=revisions):
                backend = await self._backend(revisions=revisions, enable=False)
                self._assert_blocked(await self._read(backend, kind="absence"))
                self.assertFalse(any(self.inputs))

    async def test_mixed_contract_and_alternate_routes_cannot_bypass_the_window(self):
        backend = await self._backend(revisions=False)
        await self._raw("project secret outside", END)
        for options in (
            {"extra": (EvidenceRequirement("extra", "project"),)},
            {"routes": ("native", "census")},
            {"routes": ("census", "semantic")},
        ):
            with self.subTest(options=options):
                self._assert_blocked(await self._read(backend, **options))
                self.assertFalse(any(self.inputs))

    async def test_ordinary_event_cannot_be_silently_dropped_from_revision_census(self):
        backend = await self._backend()
        await self._raw("unregistered project", START)
        self._assert_blocked(await self._read(backend, kind="absence"))
        self.assertFalse(self.inputs)

    async def test_erased_current_revision_cannot_promote_the_previous_revision(self):
        backend = await self._backend()
        await self._observe(backend, 1, START, "original")
        current = await self._observe(backend, 2, START, "corrected")
        await self.memory.forget(memory_ids=(current.event_id,), erase=True)
        self._assert_complete(await self._read(backend, kind="absence"), {}, absence=True)
        with self.assertRaises(ValueError):
            await self._observe(backend, 1, START, "original")
        with self.assertRaises(ValueError):
            await self._observe(backend, 2, START, "corrected")

    async def test_missing_domain_never_reads_unrestricted_inputs(self):
        backend = await self._backend()
        await self._observe(backend, 1, START, "project superseded")
        await self._observe(backend, 2, END, "project outside")
        for routes in (("census",), ("native", "census")):
            self._assert_blocked(await self._read(backend, domain="aug-typo", routes=routes))
            self.assertFalse(self.inputs)

    async def test_replacing_then_restoring_the_current_mapping_invalidates_old_receipt(self):
        backend = await self._backend()
        first = await self._observe(backend, 1, START, "project")

        async def change():
            with closing(sqlite3.connect(self.path)) as db, db:
                for value in (0, 1):
                    db.execute(
                        "UPDATE research_census_revisions SET is_current=? WHERE event_id=?",
                        (value, first.event_id),
                    )

        self._assert_blocked(await self._read(backend, change=change))
        self.assertEqual(self.changes, [None])
        self._assert_complete(await self._read(backend), {first.event_id: "project"})

    async def test_scan_overflow_does_not_certify_an_empty_window_or_call_reader(self):
        policy = SQLiteCensusPolicy(
            "aug", "project", max_rows=1, window=SQLiteCensusWindow(START, END), max_scan=2,
        )
        backend = SQLiteResearchBackend.from_memory(self.memory, census_policies=(policy,))
        await backend.enable_census_epochs(self.scope)
        for i in range(3):
            await self._raw(f"project outside {i}", END)
        result = await self._read(backend, kind="absence")
        self._assert_blocked(result)
        self.assertFalse(self.inputs)
        self.assertIn("census_scan_budget_exceeded", [e.outcome for e in result.events])
