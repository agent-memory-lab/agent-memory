"""Native recovery gates model dispatch and the later publication transaction."""

import io
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from test_atom_admission import POLICY as TYPED_POLICY
from test_atom_admission import SELF, TOOL, at, atom, source
from test_atom_extraction import AUTHORITY, POLICY

from agent_memory import AgentMemory, MemoryScope
from agent_memory.consolidation.admission_runtime import AdmissionEngine
from agent_memory.consolidation.atom_extraction import AtomExtractionPipeline
from agent_memory.consolidation.extraction_rules import RuleBasedAtomAdapter
from agent_memory.operations.purge_restore import PurgeRestore
from agent_memory.operations.retention import RetentionError
from agent_memory.operations.sqlite_restore_readiness import SQLiteRestoreReadiness
from agent_memory.providers import MetadataClaimExtractor


class _ObservedExtractor(MetadataClaimExtractor):
    def __init__(self):
        self.calls = []
        self.before_return = None

    async def extract_with_report(self, event):
        self.calls.append(event.id)
        result = await super().extract_with_report(event)
        if self.before_return is not None:
            await self.before_return()
        return result


class RestoreDispatchTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.scope = MemoryScope("restore-dispatch", user_id="alice", session_id="one")
        self.extractor = _ObservedExtractor()
        self.memory = await self.enterAsyncContext(AgentMemory.local(
            self.home / "memory.db", scope=self.scope, extractor=self.extractor,
        ))
        self.kernel = self.memory.provider
        self.repository = self.kernel._repository
        stream = io.BytesIO()
        operator = PurgeRestore(
            self.repository, self.scope, authority_id="dispatch-authority",
            secret=b"dispatch-recovery-integrity-test-secret-32", actor="operator",
        )
        checkpoint = await operator.export_stream(stream)
        self.gate = SQLiteRestoreReadiness(
            lambda: {self.scope: checkpoint}, recovery_id="interrupt-model-work",
        )

    def _counts(self):
        with closing(sqlite3.connect(self.home / "memory.db")) as db:
            return {
                table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in (
                    "events", "claims", "admission_records", "admission_versions",
                    "state_deltas", "artifacts", "derived_entries", "derived_dependencies",
                )
            }

    async def _remember(self):
        return await self.memory.remember(
            "I live in Hangzhou", idempotency_key="ordinary-remember",
            claims=({"key": "home_city", "value": "Hangzhou", "text": "I live in Hangzhou"},),
        )

    async def _extract(self, adapter, identity):
        return await self.kernel.extract_event(
            source(self.scope, "我住在杭州。", identity=identity, idempotency=identity),
            pipeline=AtomExtractionPipeline(adapter, adapter), authority=AUTHORITY, policy=POLICY,
        )

    async def test_already_open_memory_does_not_dispatch_extractor_while_pending(self):
        before = self._counts()
        self.assertEqual(await self.gate.begin(self.repository), "pending")
        with self.assertRaises(RetentionError):
            await self._remember()
        self.assertEqual(self.extractor.calls, [])
        self.assertEqual(self._counts(), before)

    async def test_recovery_started_by_generator_prevents_reviewer_and_admission(self):
        calls = []
        gate, repository = self.gate, self.repository

        class Adapter(RuleBasedAtomAdapter):
            async def generate_atoms(self, event):
                generated = await super().generate_atoms(event)
                if not generated:
                    raise AssertionError("the real grammar must produce a candidate")
                calls.append("generator")
                await gate.begin(repository)
                return generated

            async def review_atoms(self, event, candidates):
                calls.append("reviewer")
                return await super().review_atoms(event, candidates)

        before = self._counts()
        with self.assertRaises(RetentionError):
            await self._extract(Adapter("alice"), "generator-interrupted")
        self.assertEqual(calls, ["generator"])
        self.assertEqual(self._counts(), before)
        async with self.repository.unit_of_work() as uow:
            self.assertIsNone(await uow.get_source_event(self.scope, "generator-interrupted"))

    async def test_recovery_started_by_reviewer_blocks_native_publication(self):
        calls = []
        gate, repository = self.gate, self.repository

        class Adapter(RuleBasedAtomAdapter):
            async def generate_atoms(self, event):
                calls.append("generator")
                return await super().generate_atoms(event)

            async def review_atoms(self, event, candidates):
                reviews = await super().review_atoms(event, candidates)
                if not reviews or any(review.faithfulness != "supported" for review in reviews):
                    raise AssertionError("the real reviewer must support these candidates")
                calls.append("reviewer")
                await gate.begin(repository)
                return reviews

        before = self._counts()
        with self.assertRaises(RetentionError):
            await self._extract(Adapter("alice"), "reviewer-interrupted")
        self.assertEqual(calls, ["generator", "reviewer"])
        self.assertEqual(self._counts(), before)
        async with self.repository.unit_of_work() as uow:
            self.assertIsNone(await uow.get_source_event(self.scope, "reviewer-interrupted"))

    async def test_recovery_started_inside_ordinary_extractor_prevents_event_write(self):
        before = self._counts()

        async def interrupt():
            self.assertEqual(await self.gate.begin(self.repository), "pending")

        self.extractor.before_return = interrupt
        with self.assertRaises(RetentionError):
            await self._remember()
        self.assertEqual(len(self.extractor.calls), 1)
        self.assertEqual(self._counts(), before)
        async with self.repository.unit_of_work() as uow:
            self.assertIsNone(await uow.get_source_event(self.scope, self.extractor.calls[0]))
            self.assertIsNone(await uow.find_event_by_idempotency(self.scope, "ordinary-remember"))

    async def test_same_real_rule_pipeline_publishes_without_recovery(self):
        receipt = await self._extract(RuleBasedAtomAdapter("alice"), "uninterrupted")
        self.assertEqual(receipt.processing_state, "completed")
        self.assertEqual([decision.action for decision in receipt.decisions], ["ACCEPT"])
        self.assertEqual(receipt.generation_calls, 1)
        self.assertEqual(receipt.review_calls, 1)
        self.assertEqual(self._counts()["claims"], 1)
        self.assertEqual(self._counts()["admission_records"], 1)
        async with self.repository.unit_of_work() as uow:
            self.assertIsNotNone(await uow.get_source_event(self.scope, "uninterrupted"))

    async def _typed_city(self):
        return await self.memory.remember_atoms(
            "Alice lives in Hangzhou", [atom()], authority=SELF, policy=TYPED_POLICY,
            occurred_at=at(1), idempotency_key="typed-city",
        )

    async def _typed_payment(self):
        return await self.memory.remember_atoms(
            "Invoice is paid",
            [atom(True, predicate="paid", text="Invoice is paid", source_quote="Invoice is paid")],
            authority=SELF, policy=TYPED_POLICY, occurred_at=at(1), idempotency_key="typed-paid",
        )

    async def _resolve_payment(self, identity):
        return await self.memory.resolve_atom(
            identity, "Invoice is paid", authority=TOOL, policy=TYPED_POLICY,
            expected_version=1, accept=True, source_quote="Invoice is paid",
            support_from=at(1), occurred_at=at(5),
        )

    async def _retract_city(self, identity):
        return await self.memory.retract_atom(
            identity, "Alice no longer lives in Hangzhou", authority=SELF, policy=TYPED_POLICY,
            expected_version=1, valid_to=at(5), source_quote="Alice no longer lives in Hangzhou",
            occurred_at=at(5), idempotency_key="terminate-city",
        )

    async def test_pending_restore_blocks_explicit_typed_admission(self):
        before = self._counts()
        await self.gate.begin(self.repository)
        with self.assertRaises(RetentionError):
            await self._typed_city()
        self.assertEqual(self._counts(), before)

    async def test_pending_restore_blocks_typed_duplicates_reviews_and_retractions(self):
        city = await self._typed_city()
        paid = await self._typed_payment()
        self.assertEqual([d.action for d in city.decisions], ["ACCEPT"])
        self.assertEqual(paid.pending_ids, paid.candidate_ids)
        before = self._counts()
        await self.gate.begin(self.repository)
        engine = AdmissionEngine(self.repository)
        for operation in (
            self._typed_city,
            lambda: self._resolve_payment(paid.candidate_ids[0]),
            lambda: self._retract_city(city.candidate_ids[0]),
            # These calls exercise the actual native UoW fences, independently
            # of the public kernel entry check or its final context-manager exit.
            lambda: engine.admit(
                source(self.scope, "Alice lives in Hangzhou", idempotency="typed-city"),
                [atom()], authority=SELF, policy=TYPED_POLICY,
            ),
            lambda: engine.resolve(
                self.scope, paid.candidate_ids[0],
                event=source(self.scope, "Invoice is paid", day=5),
                authority=TOOL, policy=TYPED_POLICY, expected_version=1,
                accept=True, source_quote="Invoice is paid", support_from=at(1),
            ),
            lambda: engine.retract(
                self.scope, city.candidate_ids[0],
                event=source(self.scope, "Alice no longer lives in Hangzhou", day=5),
                authority=SELF, policy=TYPED_POLICY, expected_version=1,
                valid_to=at(5), source_quote="Alice no longer lives in Hangzhou",
            ),
        ):
            with self.subTest(operation=operation), self.assertRaises(RetentionError):
                await operation()
        self.assertEqual(self._counts(), before)
        for identity in (*city.candidate_ids, *paid.candidate_ids):
            self.assertEqual((await self.repository.admission_record(self.scope, identity))["version"], 1)

    async def test_recovery_between_typed_entry_and_native_transaction_prevents_commit(self):
        before = self._counts()
        uow_type = type(self.repository.unit_of_work())
        enter = uow_type.__aenter__
        interrupted = []

        async def interleave(uow):
            if uow._repository is self.repository and not interrupted:
                interrupted.append(True)
                # The kernel has already admitted the operation; recovery wins
                # before this operation acquires its real SQLite write lock.
                await self.gate.begin(self.repository)
            return await enter(uow)

        with patch.object(uow_type, "__aenter__", interleave):
            with self.assertRaises(RetentionError):
                await self._typed_city()
        self.assertEqual(interrupted, [True])
        self.assertEqual(self._counts(), before)
        async with self.repository.unit_of_work() as uow:
            self.assertIsNone(await uow.find_event_by_idempotency(self.scope, "typed-city"))

    async def test_typed_duplicate_review_and_retraction_work_without_recovery(self):
        city = await self._typed_city()
        duplicate = await self._typed_city()
        self.assertTrue(duplicate.duplicate)
        self.assertEqual(city.candidate_ids, duplicate.candidate_ids)
        paid = await self._typed_payment()
        self.assertEqual(paid.pending_ids, paid.candidate_ids)
        resolved = await self._resolve_payment(paid.candidate_ids[0])
        self.assertEqual([d.action for d in resolved.decisions], ["ACCEPT"])
        retracted = await self._retract_city(city.candidate_ids[0])
        self.assertEqual([d.action for d in retracted.decisions], ["ACCEPT"])
        row = await self.repository.admission_record(self.scope, city.candidate_ids[0])
        self.assertEqual(row["version"], 2)
        self.assertEqual(row["payload"]["valid_to"], at(5).isoformat())
