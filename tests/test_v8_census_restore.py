"""Real SQLite backup recovery must not resurrect census authority or tickets."""

import asyncio
import io
import multiprocessing
import os
import sqlite3
from contextlib import AsyncExitStack, closing
from dataclasses import replace
from datetime import UTC, datetime
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import ForgetMode, ForgetRequest, MemoryEvent, MemoryQuery
from agent_memory.operations.purge_restore import PurgeRestore
from agent_memory.operations.restore_readiness import RestoreReadiness
from agent_memory.operations.retention import RetentionError
from agent_memory.operations.sqlite_restore_readiness import SQLiteRestoreReadiness
from agent_memory.retrieval.evidence_research import EvidenceRequirement, QueryContract
from agent_memory.retrieval.evidence_research_adapters import (
    SQLiteCensusPolicy,
    SQLiteResearchBackend,
)
from agent_memory.retrieval.evidence_research_contracts import CallAllowance
from agent_memory.retrieval.sqlite_census_delivery import SQLiteCensusDelivery


SECRET = b"census-restore-test-integrity-secret-32-bytes"
OCCURRED = datetime(2025, 8, 15, tzinfo=UTC)
DENIED = (RetentionError, PermissionError, ValueError)


def _interrupt_recovery(path, pins, recovery_id, operation, before_commit):
    """Kill a real process after native mutation or after durable acknowledgement."""
    from agent_memory.operations import sqlite_restore_state
    from agent_memory.sqlite import SQLiteMemoryRepository

    codes = {("begin", True): 71, ("begin", False): 72,
             ("complete", True): 73, ("complete", False): 74}
    code = codes[operation, before_commit]
    if before_commit:
        original = getattr(sqlite_restore_state, operation)

        def interrupted(*args, **kwargs):
            result = original(*args, **kwargs)
            if result not in ("pending", "ready"):
                raise AssertionError(result)
            # This runs on the native transaction worker before UoW commit.
            os._exit(code)

        setattr(sqlite_restore_state, operation, interrupted)

    async def child():
        repository = SQLiteMemoryRepository(path)
        await repository.initialize()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id=recovery_id)
        result = await getattr(gate, operation)(repository)
        if result not in ("pending", "ready"):
            raise AssertionError(result)
        # The operation has committed; the parent has not received confirmation.
        os._exit(code)

    asyncio.run(child())


class CensusRestoreTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.handles = await self.enterAsyncContext(AsyncExitStack())
        self.scope = MemoryScope("restore", user_id="alice", session_id="one")
        # These are exactly the potential parent partitions registered by the
        # census, including partitions that have never contained an event.
        self.scopes = tuple(
            MemoryScope(self.scope.tenant_id, self.scope.namespace, *ids)
            for ids in product((None, "alice"), (None,), (None,), (None, "one"))
        )
        self.policy = SQLiteCensusPolicy("projects", "project", current_revisions=True)
        self.contract = QueryContract(
            MemoryQuery(self.scope, "projects", request_id="before-restore"),
            (EvidenceRequirement("rows", "project", "enumeration", ("census",), "projects"),),
            actor="Lin",
        )
        self.memory, self.backend, self.ledger = await self._open()
        await self._grant(self.ledger)
        result = await self._observe(self.backend, 1, "Orion project")
        self.source_id = result.event_id

    async def _open(self, name="live.db", *, gate=None, enable=True):
        memory = await self.handles.enter_async_context(
            AgentMemory.local(self.home / name, scope=self.scope, restore_readiness=gate)
        )
        backend = SQLiteResearchBackend.from_memory(memory, census_policies=(self.policy,))
        if enable:
            await backend.enable_census_epochs(self.scope)
        return memory, backend, SQLiteCensusDelivery(backend) if enable else None

    async def _grant(self, ledger, *, allowed=True):
        await ledger.set_access(
            actor="Lin", purpose="audit", domain="projects", allowed=allowed,
        )

    async def _observe(self, backend, revision, content):
        return await backend.observe_census_revision(
            "projects", source_id="job-1", revision=revision, content=content,
            occurred_at=OCCURRED, actor="host",
        )

    def _query(self, request_id):
        return replace(self.contract, query=replace(self.contract.query, request_id=request_id))

    async def _prepare(self, ledger, contract=None):
        return await ledger.prepare(
            contract or self.contract, actor="Lin", purpose="audit", ttl_seconds=600,
        )

    async def _commit(self, ledger, ticket, contract=None):
        return await ledger.commit(ticket, contract or self.contract, actor="Lin", purpose="audit")

    def _operator(self, repository, scope):
        return PurgeRestore(
            repository, scope, authority_id="restore-authority", secret=SECRET, actor="operator",
        )

    async def _export(self, repository=None, *, scopes=None):
        repository = repository or self.backend.repository
        pins, streams = {}, {}
        for scope in scopes or self.scopes:
            stream = io.BytesIO()
            pins[scope] = await self._operator(repository, scope).export_stream(stream)
            streams[scope] = stream.getvalue()
        return pins, streams

    async def _replay(self, gate, repository, streams):
        for scope, body in streams.items():
            await gate.replay(
                self._operator(repository, scope), io.BytesIO(body), reason="restore-test",
            )

    async def _backup(self, name="backup.db"):
        with closing(self.backend.repository._connect()) as source, closing(
            sqlite3.connect(self.home / name)
        ) as target:
            source.backup(target)
        return await self._open(name)

    @staticmethod
    def _attach(backend, gate):
        # This is the same host-owned kernel setting accepted by AgentMemory.local.
        backend.kernel.restore_readiness = gate

    def _store_id(self, name="live.db"):
        with closing(sqlite3.connect(self.home / name)) as db:
            return db.execute("SELECT store_id FROM research_delivery_store").fetchone()[0]

    def _grants(self, name="live.db"):
        with closing(sqlite3.connect(self.home / name)) as db:
            return db.execute(
                "SELECT access_key,policy_hash,allowed,generation "
                "FROM research_delivery_access ORDER BY access_key"
            ).fetchall()

    async def _assert_ungated_reopen_rejected(self, name="live.db"):
        memory = AgentMemory.local(self.home / name, scope=self.scope)
        try:
            with self.assertRaises(DENIED):
                await memory.initialize()
        finally:
            await memory.__aexit__(None, None, None)

    async def _crash(self, name, pins, identity, operation, before_commit):
        worker = multiprocessing.get_context("spawn").Process(
            target=_interrupt_recovery,
            args=(self.home / name, pins, identity, operation, before_commit),
        )
        worker.start()
        try:
            await asyncio.to_thread(worker.join, 30)
            expected = {("begin", True): 71, ("begin", False): 72,
                        ("complete", True): 73, ("complete", False): 74}
            self.assertEqual(worker.exitcode, expected[operation, before_commit])
        finally:
            if worker.is_alive():
                worker.terminate()
                worker.join()
            worker.close()

    def _assert_denied(self, result):
        self.assertIsInstance(result, str)
        self.assertNotIn(result, ("accepted", "already_registered"))

    async def _search(self, backend, contract=None):
        contract = contract or self.contract
        return await backend.search(
            contract, contract.requirements[0], "census",
            CallAllowance("restore-search", 100_000, 4096, 0, 10_000),
        )

    async def test_empty_journal_and_old_receipt_do_not_resurrect_grant_or_ticket(self):
        pins, streams = await self._export()
        self.assertTrue(all(pin["head"] == 0 for pin in pins.values()))
        # The physical backup deliberately includes valid legacy replay receipts.
        legacy = RestoreReadiness(lambda: pins)
        await self._replay(legacy, self.backend.repository, streams)
        ticket = await self._prepare(self.ledger)
        _, restored, ledger = await self._backup()
        await self._grant(self.ledger, allowed=False)
        self.assertEqual(await self._commit(self.ledger, ticket), "stale_decision")

        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="physical-restore-1")
        self.assertEqual(await gate.begin(restored.repository), "pending")
        self._attach(restored, gate)
        await self._replay(gate, restored.repository, streams)
        self.assertEqual(await gate.complete(restored.repository), "ready")
        self._assert_denied(await self._commit(ledger, ticket))
        fresh = self._query("after-restore")
        with self.assertRaises(DENIED):
            await self._prepare(ledger, fresh)
        await self._grant(ledger)
        self.assertEqual(await self._commit(ledger, await self._prepare(ledger, fresh), fresh), "accepted")

    async def test_pending_blocks_existing_and_reopened_ungated_adapters(self):
        ticket = await self._prepare(self.ledger)
        pins, _ = await self._export()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="pending")
        self.assertEqual(await gate.begin(self.backend.repository), "pending")
        for operation in (
            lambda: self._prepare(self.ledger, self._query("pending-request")),
            lambda: self._commit(self.ledger, ticket),
            lambda: self._grant(self.ledger),
            lambda: self._search(self.backend),
            lambda: self._observe(self.backend, 2, "must not be observed"),
            lambda: self.backend.enable_census_epochs(self.scope),
            lambda: self.backend.kernel.retrieve(self.contract.query),
            lambda: self.backend.kernel.get_state(self.scope),
        ):
            with self.subTest(operation=operation), self.assertRaises(DENIED):
                await operation()
        await self._assert_ungated_reopen_rejected()

    async def test_same_recovery_attempt_does_not_repeat_rotation_or_revoke_new_grant(self):
        pins, streams = await self._export()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="stable-attempt")
        original_store = self._store_id()
        self.assertEqual(await gate.begin(self.backend.repository), "pending")
        pending_store = self._store_id()
        self.assertNotEqual(original_store, pending_store)
        self.assertEqual(await gate.begin(self.backend.repository), "pending")
        self.assertEqual(self._store_id(), pending_store)
        self._attach(self.backend, gate)
        await self._replay(gate, self.backend.repository, streams)
        self.assertEqual(await gate.complete(self.backend.repository), "ready")
        await self._grant(self.ledger)
        fresh = self._query("same-attempt-ready")
        ticket = await self._prepare(self.ledger, fresh)
        self.assertEqual(await gate.begin(self.backend.repository), "ready")
        self.assertEqual(await gate.complete(self.backend.repository), "ready")
        self.assertEqual(self._store_id(), pending_store)
        self.assertEqual(await self._commit(self.ledger, ticket, fresh), "accepted")

    async def test_new_recovery_replaces_generation_and_old_gate_cannot_restore_it(self):
        pins, streams = await self._export()
        first = SQLiteRestoreReadiness(lambda: pins, recovery_id="first-generation")
        await first.begin(self.backend.repository)
        self._attach(self.backend, first)
        await self._replay(first, self.backend.repository, streams)
        await first.complete(self.backend.repository)
        await self._grant(self.ledger)
        before = self._query("first-generation-request")
        old_ticket = await self._prepare(self.ledger, before)

        second = SQLiteRestoreReadiness(lambda: pins, recovery_id="second-generation")
        self.assertEqual(await second.begin(self.backend.repository), "pending")
        self.assertNotEqual(self._store_id(), old_ticket.store_id)
        for operation in (
            lambda: first.begin(self.backend.repository),
            lambda: first.complete(self.backend.repository),
            lambda: self._commit(self.ledger, old_ticket, before),
        ):
            with self.assertRaises(DENIED):
                await operation()
        self._attach(self.backend, second)
        await self._replay(second, self.backend.repository, streams)
        await second.complete(self.backend.repository)
        self._assert_denied(await self._commit(self.ledger, old_ticket, before))
        await self._grant(self.ledger)
        after = self._query("second-generation-request")
        self.assertEqual(await self._commit(self.ledger, await self._prepare(self.ledger, after), after), "accepted")

    async def test_completion_requires_begin_and_every_pinned_partition(self):
        pins, streams = await self._export()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="all-partitions")
        with self.assertRaises(DENIED):
            await gate.complete(self.backend.repository)
        await gate.begin(self.backend.repository)
        await self._replay(gate, self.backend.repository, {self.scope: streams[self.scope]})
        with self.assertRaises(DENIED):
            await gate.complete(self.backend.repository)
        self._attach(self.backend, gate)
        with self.assertRaises(DENIED):
            await self._search(self.backend)
        await self._replay(gate, self.backend.repository, streams)
        self.assertEqual(await gate.complete(self.backend.repository), "ready")

    async def _assert_incomplete_manifest_rejected(self, pins, streams, identity):
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id=identity)
        try:
            await gate.begin(self.backend.repository)
        except DENIED:
            return
        await self._replay(gate, self.backend.repository, streams)
        with self.assertRaises(DENIED):
            await gate.complete(self.backend.repository)

    async def test_manifest_cannot_omit_empty_registered_parent_partition(self):
        pins, streams = await self._export()
        parent = MemoryScope(self.scope.tenant_id, self.scope.namespace)
        self.assertEqual(pins[parent]["head"], 0)
        del pins[parent]
        del streams[parent]
        await self._assert_incomplete_manifest_rejected(pins, streams, "missing-parent")

    async def test_manifest_cannot_omit_existing_unregistered_event_partition(self):
        other = replace(self.scope, user_id="bob", session_id="outside")
        await self.backend.kernel.ingest_event(MemoryEvent(other, "note", "separate private event"))
        pins, streams = await self._export()
        self.assertNotIn(other, pins)
        await self._assert_incomplete_manifest_rejected(pins, streams, "missing-event-partition")

    async def test_pin_advancement_blocks_completion_until_latest_deletion_replayed(self):
        _, restored, ledger = await self._backup()
        pins, streams = await self._export()
        live_pins = dict(pins)
        gate = SQLiteRestoreReadiness(lambda: live_pins, recovery_id="advancing-pin")
        await gate.begin(restored.repository)
        self._attach(restored, gate)
        await self._replay(gate, restored.repository, streams)
        await self.backend.kernel.forget(ForgetRequest(
            self.scope, memory_ids=(self.source_id,), mode=ForgetMode.ERASE,
        ))
        latest, latest_streams = await self._export()
        live_pins.update(latest)
        with self.assertRaises(DENIED):
            await gate.complete(restored.repository)
        with self.assertRaises(DENIED):
            await self._search(restored)
        await self._replay(gate, restored.repository, latest_streams)
        self.assertEqual(await gate.complete(restored.repository), "ready")
        await self._grant(ledger)
        fresh = self._query("latest-pin-request")
        self.assertEqual(await self._commit(ledger, await self._prepare(ledger, fresh), fresh), "accepted")
        batch = await self._search(restored, fresh)
        self.assertFalse(batch.bundle.relevant_memories)
        self.assertEqual(len(batch.receipts), 1)

    async def test_truncated_stream_does_not_partially_delete_or_release_pending(self):
        _, restored, _ = await self._backup()
        await self.backend.kernel.forget(ForgetRequest(
            self.scope, memory_ids=(self.source_id,), mode=ForgetMode.ERASE,
        ))
        pins, streams = await self._export()
        self.assertGreater(pins[self.scope]["head"], 0)
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="bad-stream")
        await gate.begin(restored.repository)
        self._attach(restored, gate)
        only_manifest = streams[self.scope].splitlines(keepends=True)[0]
        with self.assertRaises(DENIED):
            await self._replay(gate, restored.repository, {self.scope: only_manifest})
        async with restored.repository.unit_of_work() as uow:
            self.assertIsNotNone(await uow.get_source_event(self.scope, self.source_id))
            self.assertEqual(await uow.purge_head(self.scope), 0)
        with self.assertRaises(DENIED):
            await gate.complete(restored.repository)
        with self.assertRaises(DENIED):
            await self._search(restored)
        await self._replay(gate, restored.repository, streams)
        self.assertEqual(await gate.complete(restored.repository), "ready")
        async with restored.repository.unit_of_work() as uow:
            self.assertIsNone(await uow.get_source_event(self.scope, self.source_id))

    async def test_ready_recovery_still_requires_matching_gate(self):
        pins, streams = await self._export()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="matching-gate")
        await gate.begin(self.backend.repository)
        await self._replay(gate, self.backend.repository, streams)
        await gate.complete(self.backend.repository)
        with self.assertRaises(DENIED):
            await self._search(self.backend)
        with self.assertRaises(DENIED):
            await self._grant(self.ledger)
        await self._assert_ungated_reopen_rejected()
        with self.assertRaises(DENIED):
            await self.backend.kernel.retrieve(self.contract.query)
        self._attach(self.backend, SQLiteRestoreReadiness(lambda: pins, recovery_id="wrong-gate"))
        with self.assertRaises(DENIED):
            await self._search(self.backend)
        self._attach(self.backend, gate)
        self.assertEqual(len((await self._search(self.backend)).receipts), 1)

    async def test_ordinary_reopen_preserves_prepared_and_registered_ticket(self):
        ticket = await self._prepare(self.ledger)
        await self.handles.aclose()
        _, _, reopened = await self._open()
        self.assertEqual(await self._commit(reopened, ticket), "accepted")
        await self.handles.aclose()
        _, _, restarted = await self._open()
        self.assertEqual(await self._commit(restarted, ticket), "already_registered")

    async def test_erased_current_revision_does_not_revive_older_source_after_restore(self):
        current = await self._observe(self.backend, 2, "Orion revised project")
        _, restored, ledger = await self._backup()
        await self.backend.kernel.forget(ForgetRequest(
            self.scope, memory_ids=(current.event_id,), mode=ForgetMode.ERASE,
        ))
        pins, streams = await self._export()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="erased-revision")
        await gate.begin(restored.repository)
        self._attach(restored, gate)
        await self._replay(gate, restored.repository, streams)
        await gate.complete(restored.repository)
        await self._grant(ledger)
        fresh = self._query("after-erasure")
        batch = await self._search(restored, fresh)
        self.assertFalse(batch.bundle.relevant_memories)
        self.assertEqual(len(batch.receipts), 1)
        self.assertFalse(batch.receipts[0].source_versions)
        async with restored.repository.unit_of_work() as uow:
            self.assertIsNotNone(await uow.get_source_event(self.scope, self.source_id))
            self.assertIsNone(await uow.get_source_event(self.scope, current.event_id))
        self.assertEqual(await self._commit(ledger, await self._prepare(ledger, fresh), fresh), "accepted")

    async def _check_begin_process_loss(self, before_commit):
        ticket = await self._prepare(self.ledger)
        _, restored, ledger = await self._backup()
        pins, streams = await self._export()
        previous_store = self._store_id("backup.db")
        identity = "crashed-begin"
        await self._crash("backup.db", pins, identity, "begin", before_commit)
        if before_commit:
            # Neither the authority rotation nor pending marker may half-commit.
            self.assertEqual(self._store_id("backup.db"), previous_store)
            self.assertEqual(await self._commit(ledger, ticket), "accepted")
        else:
            self.assertNotEqual(self._store_id("backup.db"), previous_store)
            with self.assertRaises(DENIED):
                await self._commit(ledger, ticket)
            await self._assert_ungated_reopen_rejected("backup.db")

        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id=identity)
        self.assertEqual(await gate.begin(restored.repository), "pending")
        rotated = self._store_id("backup.db")
        self.assertNotEqual(rotated, previous_store)
        self.assertEqual(await gate.begin(restored.repository), "pending")
        self.assertEqual(self._store_id("backup.db"), rotated)
        self._attach(restored, gate)
        await self._replay(gate, restored.repository, streams)
        self.assertEqual(await gate.complete(restored.repository), "ready")
        self._assert_denied(await self._commit(ledger, ticket))
        fresh = self._query("after-crashed-begin")
        with self.assertRaises(DENIED):
            await self._prepare(ledger, fresh)
        await self._grant(ledger)
        self.assertEqual(await self._commit(ledger, await self._prepare(ledger, fresh), fresh), "accepted")

    async def test_begin_process_exit_before_commit_rolls_back_every_mutation(self):
        await self._check_begin_process_loss(True)

    async def test_begin_process_exit_after_commit_preserves_pending_and_retry_identity(self):
        await self._check_begin_process_loss(False)

    async def _check_complete_process_loss(self, before_commit):
        ticket = await self._prepare(self.ledger)
        _, restored, ledger = await self._backup()
        pins, streams = await self._export()
        identity = "crashed-complete"
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id=identity)
        await gate.begin(restored.repository)
        self._attach(restored, gate)
        await self._replay(gate, restored.repository, streams)
        pending_store = self._store_id("backup.db")
        await self._crash("backup.db", pins, identity, "complete", before_commit)
        self.assertEqual(self._store_id("backup.db"), pending_store)
        if before_commit:
            with self.assertRaises(DENIED):
                await gate.verify(restored.repository, self.scope)
            self.assertEqual(await gate.begin(restored.repository), "pending")
        else:
            await gate.verify(restored.repository, self.scope)
            self.assertEqual(await gate.begin(restored.repository), "ready")
        self.assertEqual(await gate.complete(restored.repository), "ready")
        self.assertEqual(await gate.complete(restored.repository), "ready")
        self.assertEqual(await gate.begin(restored.repository), "ready")
        self.assertEqual(self._store_id("backup.db"), pending_store)
        self._assert_denied(await self._commit(ledger, ticket))
        fresh = self._query("after-crashed-complete")
        with self.assertRaises(DENIED):
            await self._prepare(ledger, fresh)
        await self._grant(ledger)
        prepared = await self._prepare(ledger, fresh)
        self.assertEqual(await self._commit(ledger, prepared, fresh), "accepted")
        self.assertEqual(await self._commit(ledger, prepared, fresh), "already_registered")

    async def test_complete_process_exit_before_commit_keeps_restore_pending(self):
        await self._check_complete_process_loss(True)

    async def test_complete_process_exit_after_commit_retries_without_new_authority(self):
        await self._check_complete_process_loss(False)

    async def test_ready_begin_rechecks_advanced_pin_without_rotating_or_revoking(self):
        _, restored, ledger = await self._backup()
        pins, streams = await self._export()
        live_pins = dict(pins)
        gate = SQLiteRestoreReadiness(lambda: live_pins, recovery_id="ready-new-pin")
        await gate.begin(restored.repository)
        self._attach(restored, gate)
        await self._replay(gate, restored.repository, streams)
        await gate.complete(restored.repository)
        await self._grant(ledger)
        fresh = self._query("before-pin-advances")
        ticket = await self._prepare(ledger, fresh)
        store, grants = self._store_id("backup.db"), self._grants("backup.db")

        await self.backend.kernel.forget(ForgetRequest(
            self.scope, memory_ids=(self.source_id,), mode=ForgetMode.ERASE,
        ))
        latest, latest_streams = await self._export()
        live_pins.update(latest)
        with self.assertRaises(RetentionError):
            await gate.begin(restored.repository)
        self.assertEqual(self._store_id("backup.db"), store)
        self.assertEqual(self._grants("backup.db"), grants)
        with self.assertRaises(RetentionError):
            await self._commit(ledger, ticket, fresh)
        await self._replay(gate, restored.repository, latest_streams)
        self.assertEqual(await gate.complete(restored.repository), "ready")
        self._assert_denied(await self._commit(ledger, ticket, fresh))
        after = self._query("after-pin-synchronized")
        # Rechecking the same recovery attempt did not silently revoke the grant.
        self.assertEqual(await self._commit(ledger, await self._prepare(ledger, after), after), "accepted")

    async def test_ready_begin_rejects_unavailable_manifest_without_losing_grants(self):
        pins, streams = await self._export()
        available = [True]

        def latest():
            if not available[0]:
                raise OSError("external pin store is unavailable")
            return pins

        gate = SQLiteRestoreReadiness(latest, recovery_id="ready-pin-unavailable")
        await gate.begin(self.backend.repository)
        self._attach(self.backend, gate)
        await self._replay(gate, self.backend.repository, streams)
        await gate.complete(self.backend.repository)
        await self._grant(self.ledger)
        fresh = self._query("pin-store-recovers")
        ticket = await self._prepare(self.ledger, fresh)
        store, grants = self._store_id(), self._grants()
        available[0] = False
        with self.assertRaises(RetentionError):
            await gate.begin(self.backend.repository)
        self.assertEqual(self._store_id(), store)
        self.assertEqual(self._grants(), grants)
        with self.assertRaises(RetentionError):
            await self._commit(self.ledger, ticket, fresh)
        available[0] = True
        self.assertEqual(await gate.begin(self.backend.repository), "ready")
        self.assertEqual(await self._commit(self.ledger, ticket, fresh), "accepted")

    async def test_completion_holds_write_lock_and_ready_does_not_hide_later_purge(self):
        from agent_memory.operations import sqlite_restore_state

        pins, streams = await self._export()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="locked-promotion")
        await gate.begin(self.backend.repository)
        self._attach(self.backend, gate)
        await self._replay(gate, self.backend.repository, streams)
        complete = sqlite_restore_state.complete
        conflicts = []

        def racing_complete(db, generation):
            # The full journal check has finished, but its native transaction
            # must still exclude a concurrent purge writer until ready commits.
            with closing(sqlite3.connect(self.home / "live.db", timeout=0)) as competitor:
                try:
                    competitor.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError as error:
                    conflicts.append(error.sqlite_errorcode)
                else:
                    competitor.rollback()
                    raise AssertionError("purge writer entered between verification and ready")
            return complete(db, generation)

        with patch.object(sqlite_restore_state, "complete", racing_complete):
            self.assertEqual(await gate.complete(self.backend.repository), "ready")
        self.assertEqual(conflicts, [sqlite3.SQLITE_BUSY])
        await self._grant(self.ledger)
        fresh = self._query("before-new-local-purge")
        ticket = await self._prepare(self.ledger, fresh)
        self.assertEqual(await self._commit(self.ledger, ticket, fresh), "accepted")
        # An independently committed native purge can advance history after
        # completion. The ready row and old acceptance are not serving authority.
        await self.backend.repository.forget(ForgetRequest(
            self.scope, memory_ids=(self.source_id,), mode=ForgetMode.ERASE,
        ))
        with self.assertRaises(RetentionError):
            await self._commit(self.ledger, ticket, fresh)
        with self.assertRaises(RetentionError):
            await self._search(self.backend, fresh)

    async def test_completion_rechecks_external_pin_after_ready_update(self):
        from agent_memory.operations import sqlite_restore_state

        _, restored, ledger = await self._backup()
        pins, streams = await self._export()
        live_pins = dict(pins)
        gate = SQLiteRestoreReadiness(lambda: live_pins, recovery_id="pin-at-promotion")
        await gate.begin(restored.repository)
        self._attach(restored, gate)
        await self._replay(gate, restored.repository, streams)
        await self.backend.kernel.forget(ForgetRequest(
            self.scope, memory_ids=(self.source_id,), mode=ForgetMode.ERASE,
        ))
        latest, latest_streams = await self._export()
        complete = sqlite_restore_state.complete

        def advancing_complete(db, generation):
            # A real, signed upstream checkpoint becomes current after the
            # promotion's first pin check, while its SQLite transaction is open.
            live_pins.update(latest)
            return complete(db, generation)

        with patch.object(sqlite_restore_state, "complete", advancing_complete):
            with self.assertRaises(RetentionError):
                await gate.complete(restored.repository)
        with self.assertRaises(RetentionError):
            await self._search(restored)
        with self.assertRaises(RetentionError):
            await self._grant(ledger)
        await self._replay(gate, restored.repository, latest_streams)
        self.assertEqual(await gate.complete(restored.repository), "ready")
        await self._grant(ledger)
        fresh = self._query("pin-at-promotion-recovered")
        self.assertEqual(await self._commit(ledger, await self._prepare(ledger, fresh), fresh), "accepted")

    async def test_backup_before_erased_revision_stays_offline_even_on_restart(self):
        _, restored, ledger = await self._backup()
        current = await self._observe(self.backend, 2, "Orion revised project")
        await self.backend.kernel.forget(ForgetRequest(
            self.scope, memory_ids=(current.event_id,), mode=ForgetMode.ERASE,
        ))
        pins, streams = await self._export()
        for _ in range(2):
            gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="missing-revision")
            await gate.begin(restored.repository)
            self._attach(restored, gate)
            await self._replay(gate, restored.repository, streams)
            # An identity-only deletion cannot reconstruct revision 2's source
            # or idempotency key. Revision 1 must not become current again.
            with self.assertRaisesRegex(RetentionError, "purge_restore_identity_missing"):
                await gate.complete(restored.repository)
            with self.assertRaises(RetentionError):
                await self._grant(ledger)
            with self.assertRaises(RetentionError):
                await self._search(restored)
            with self.assertRaises(RetentionError):
                await self._observe(restored, 2, "Orion revised project")
            await self._assert_ungated_reopen_rejected("backup.db")

    async def test_ready_gate_rechecks_new_purge_identities_on_incremental_replay(self):
        _, restored, _ = await self._backup()
        pins, streams = await self._export()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="delta")
        await gate.begin(restored.repository)
        self._attach(restored, gate)
        await self._replay(gate, restored.repository, streams)
        await gate.complete(restored.repository)
        await self._search(restored)
        current = await self._observe(self.backend, 2, "Orion revised project")
        await self.backend.kernel.forget(ForgetRequest(
            self.scope, memory_ids=(current.event_id,), mode=ForgetMode.ARCHIVE,
        ))
        latest, streams = await self._export()
        pins.update(latest)
        await self._replay(gate, restored.repository, streams)
        with self.assertRaisesRegex(RetentionError, "purge_restore_identity_missing"):
            await gate.verify(restored.repository)
        with self.assertRaises(RetentionError):
            await self._search(restored)

    async def _change_pin_during_write(self, operation):
        from agent_memory.retrieval import sqlite_census_delivery as delivery

        _, restored, ledger = await self._backup()
        pins, streams = await self._export()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="pin-write")
        await gate.begin(restored.repository)
        self._attach(restored, gate)
        await self._replay(gate, restored.repository, streams)
        await gate.complete(restored.repository)
        await self.backend.kernel.forget(ForgetRequest(
            self.scope, memory_ids=(self.source_id,), mode=ForgetMode.ERASE,
        ))
        latest, streams = await self._export()
        if operation != "_set_access":
            await self._grant(ledger)
        if operation == "_commit":
            ticket = await self._prepare(ledger)
        owner = delivery if operation == "_set_access" else ledger
        write = getattr(owner, operation)

        def advance(*args):
            result = write(*args)
            pins.update(latest)
            return result

        with patch.object(owner, operation, advance):
            with self.assertRaisesRegex(RetentionError, "purge_restore_pin_changed"):
                if operation == "_set_access":
                    await self._grant(ledger)
                elif operation == "_prepare":
                    await self._prepare(ledger)
                else:
                    await self._commit(ledger, ticket)
        await self._replay(gate, restored.repository, streams)
        if operation == "_set_access":
            with self.assertRaises(PermissionError):
                await self._prepare(ledger)
        with closing(sqlite3.connect(self.home / "backup.db")) as db:
            counts = db.execute(
                "SELECT count(*),count(registered_ns) FROM research_delivery_attempts"
            ).fetchone()
            self.assertEqual(counts, (int(operation == "_commit"), 0))

    async def test_changed_pin_rolls_back_new_range_before_activation(self):
        from agent_memory.retrieval import sqlite_census_epochs as epochs

        memory, backend, _ = await self._backup()
        pins, streams = await self._export()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="new-range")
        await gate.begin(backend.repository)
        self._attach(backend, gate)
        await self._replay(gate, backend.repository, streams)
        await gate.complete(backend.repository)
        new = SQLiteResearchBackend.from_memory(
            memory, census_policies=(SQLiteCensusPolicy("other", "other"),),
        )
        register = epochs.register_ranges

        def change(*args, **kwargs):
            register(*args, **kwargs)
            del pins[self.scope]

        with patch.object(epochs, "register_ranges", change):
            with self.assertRaisesRegex(RetentionError, "purge_restore_pin_changed"):
                await new.enable_census_epochs(self.scope)
        self.assertEqual(new._census_keys, ())
        with closing(sqlite3.connect(self.home / "backup.db")) as db:
            self.assertIsNone(db.execute(
                "SELECT 1 FROM research_census_epochs WHERE event_type='other'"
            ).fetchone())

    async def test_pin_change_rolls_back_grant(self):
        await self._change_pin_during_write("_set_access")

    async def test_pin_change_rolls_back_prepare(self):
        await self._change_pin_during_write("_prepare")

    async def test_pin_change_rolls_back_registration(self):
        await self._change_pin_during_write("_commit")

    async def test_known_archived_event_and_scope_erasure_remain_recoverable(self):
        _, restored, ledger = await self._backup()
        await self.backend.kernel.forget(ForgetRequest(
            self.scope, memory_ids=(self.source_id,), mode=ForgetMode.ARCHIVE,
        ))
        pins, streams = await self._export()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="known-archive")
        await gate.begin(restored.repository)
        self._attach(restored, gate)
        await self._replay(gate, restored.repository, streams)
        self.assertEqual(await gate.complete(restored.repository), "ready")
        await self.backend.kernel.forget(ForgetRequest(
            self.scope, all_in_scope=True, mode=ForgetMode.ERASE,
        ))
        latest, streams = await self._export()
        pins.update(latest)
        await self._replay(gate, restored.repository, streams)
        self.assertEqual(await gate.complete(restored.repository), "ready")
        await self._grant(ledger)
        self.assertFalse((await self._search(restored)).bundle.relevant_memories)

    async def test_tombstone_in_another_partition_does_not_cover_unknown_identity(self):
        parent = MemoryScope(self.scope.tenant_id, self.scope.namespace)
        await self.backend.kernel.forget(ForgetRequest(
            self.scope, memory_ids=(self.source_id,), mode=ForgetMode.ERASE,
        ))
        _, restored, _ = await self._backup()
        await self.backend.kernel.forget(ForgetRequest(
            parent, memory_ids=(self.source_id,), mode=ForgetMode.ERASE,
        ))
        pins, streams = await self._export()
        self.assertGreater(pins[parent]["head"], 0)
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="partition-identity")
        await gate.begin(restored.repository)
        await self._replay(gate, restored.repository, streams)
        with self.assertRaisesRegex(RetentionError, "purge_restore_identity_missing"):
            await gate.complete(restored.repository)
