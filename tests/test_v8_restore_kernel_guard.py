"""A persisted restore fence applies to ordinary native reads and process reopen.

These tests intentionally use AgentMemory and MemoryKernel directly. A research
adapter guard alone must not make the same restored database readable elsewhere.
"""

import asyncio
import io
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import ScopeLevel
from agent_memory.operations.purge_restore import PurgeRestore
from agent_memory.operations.restore_readiness import RestoreReadiness
from agent_memory.operations.retention import RetentionError
from agent_memory.operations.sqlite_restore_readiness import SQLiteRestoreReadiness
from agent_memory.retrieval.fact_lookup import FactGroup


OWNER = "Who owns Orion?"
SECRET = b"native-kernel-restore-review-secret-32-bytes"


class RestoreKernelGuardTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.home / "memory.db"
        self.handles = await self.enterAsyncContext(AsyncExitStack())
        self.scope = MemoryScope("native-restore", user_id="alice", session_id="one")
        self.routes = {OWNER: FactGroup(ScopeLevel.SESSION, claim_key="owner")}
        self.memory = await self.handles.enter_async_context(self._memory())
        self.kernel = self.memory.provider
        self.repository = self.kernel._repository
        await self.memory.remember("Orion project research note")
        await self.memory.remember(
            "Alice", claims=({"key": "owner", "text": "Alice", "value": "Alice"},),
        )

    def _memory(self, *, gate=None):
        return AgentMemory.local(
            self.path, scope=self.scope, fact_questions=self.routes, restore_readiness=gate,
        )

    def _operator(self):
        return PurgeRestore(
            self.repository, self.scope, authority_id="native-restore-authority",
            secret=SECRET, actor="recovery-host",
        )

    async def _pins(self):
        stream = io.BytesIO()
        checkpoint = await self._operator().export_stream(stream)
        return {self.scope: checkpoint}, stream.getvalue()

    async def _ready(self, *, recovery_id="native-restore-1"):
        pins, body = await self._pins()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id=recovery_id)
        self.assertEqual(await gate.begin(self.repository), "pending")
        await gate.replay(self._operator(), io.BytesIO(body), reason="native-restore-test")
        self.assertEqual(await gate.complete(self.repository), "ready")
        self.kernel.restore_readiness = gate
        return gate, pins, body

    async def _denied_initialize(self, *, gate=None):
        reopened = self._memory(gate=gate)
        try:
            with self.assertRaises(RetentionError):
                await reopened.initialize()
            self.assertFalse(reopened._initialized)
        finally:
            await reopened.__aexit__(None, None, None)

    async def _read_control(self, memory=None):
        memory = memory or self.memory
        recalled = await memory.recall("Orion project")
        self.assertTrue(any("Orion" in item.text for item in recalled.relevant_memories))
        fact = await memory.recall_fact(OWNER)
        self.assertEqual((fact.status, fact.value), ("supported", "Alice"))
        self.assertTrue(await memory.state())

    async def test_normal_native_reads_work_before_recovery_is_enabled(self):
        await self._read_control()

    async def test_pending_fences_reads_on_already_open_ungated_memory(self):
        pins, _ = await self._pins()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="pending-native")
        self.assertEqual(await gate.begin(self.repository), "pending")
        now = datetime.now(UTC)
        reads = {
            "ordinary_recall": lambda: self.memory.recall("Orion project"),
            "registered_fact": lambda: self.memory.recall_fact(OWNER),
            "registered_write": lambda: self.memory.remember_fact(
                OWNER, "Bob", valid_from=now, idempotency_key="pending",
            ),
            "bounded_state": self.memory.state,
            "kernel_state": lambda: self.kernel.get_state(self.scope),
            "historical_state": lambda: self.kernel.get_state_at(
                self.scope, valid_at=now, known_at=now,
            ),
            "feedback_status": lambda: self.memory.feedback_status("missing", "retrieval"),
            "feedback_history": lambda: self.memory.feedback_history("retrieval"),
        }
        for name, read in reads.items():
            with self.subTest(entry=name), self.assertRaises(RetentionError):
                await read()
        entered = False
        with self.assertRaises(RetentionError):
            async with self.kernel.forwarding_read(self.scope):
                entered = True
        self.assertFalse(entered, "forwarding must not expose a pending store")

    async def test_pending_reopen_without_gate_fails_at_initialize(self):
        pins, _ = await self._pins()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="pending-reopen")
        await gate.begin(self.repository)
        await self._denied_initialize()

    async def test_ready_store_still_rejects_missing_or_legacy_gate(self):
        _, pins, _ = await self._ready()
        await self._read_control()
        self.kernel.restore_readiness = None
        with self.assertRaises(RetentionError):
            await self.memory.recall("Orion project")
        await self._denied_initialize()
        legacy = RestoreReadiness(lambda: pins)
        self.kernel.restore_readiness = legacy
        with self.assertRaises(RetentionError):
            await self.memory.recall_fact(OWNER)
        await self._denied_initialize(gate=legacy)

    async def test_matching_external_generation_reopens_and_reads_normally(self):
        _, pins, _ = await self._ready(recovery_id="normal-restart")
        fresh_gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="normal-restart")
        reopened = await self.handles.enter_async_context(self._memory(gate=fresh_gate))
        await self._read_control(reopened)
        async with reopened.provider.forwarding_read(self.scope):
            self.assertTrue(await reopened.state())
        wrong = SQLiteRestoreReadiness(lambda: pins, recovery_id="other-physical-restore")
        await self._denied_initialize(gate=wrong)

    async def _interleave_result(self, intervention):
        """Pause after real native retrieval has computed a nonempty result."""
        computed, resume = asyncio.Event(), asyncio.Event()
        original = self.kernel._retrieve
        seen = []

        async def paused(query, *args, **kwargs):
            result = await original(query, *args, **kwargs)
            seen.append(any("Orion" in item.text for item in result.relevant_memories))
            computed.set()
            await resume.wait()
            return result

        with patch.object(self.kernel, "_retrieve", paused):
            read = asyncio.create_task(self.memory.recall("Orion project"))
            try:
                await asyncio.wait_for(computed.wait(), timeout=10)
                self.assertEqual(seen, [True])
                await intervention()
                resume.set()
                with self.assertRaises(RetentionError):
                    await asyncio.wait_for(read, timeout=10)
            finally:
                resume.set()
                if not read.done():
                    read.cancel()
                await asyncio.gather(read, return_exceptions=True)

    async def test_first_recovery_begins_after_ordinary_result_was_computed(self):
        pins, _ = await self._pins()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="first-mid-read")

        async def recover():
            self.assertEqual(await gate.begin(self.repository), "pending")

        await self._interleave_result(recover)

    async def test_new_pending_generation_fences_inflight_gated_result(self):
        _, pins, _ = await self._ready(recovery_id="inflight-old")
        newer = SQLiteRestoreReadiness(lambda: pins, recovery_id="inflight-new")

        async def recover():
            self.assertEqual(await newer.begin(self.repository), "pending")

        await self._interleave_result(recover)

    async def test_new_ready_generation_and_gate_rebind_cannot_validate_old_body(self):
        _, pins, body = await self._ready(recovery_id="rebound-old")
        newer = SQLiteRestoreReadiness(lambda: pins, recovery_id="rebound-new")

        async def recover():
            await newer.begin(self.repository)
            # The deletion receipt is keyed by checkpoint and keeps its original
            # actor/reason contract; the separate recovery generation changes.
            await newer.replay(self._operator(), io.BytesIO(body), reason="native-restore-test")
            self.assertEqual(await newer.complete(self.repository), "ready")
            self.kernel.restore_readiness = newer

        await self._interleave_result(recover)
        await self._read_control()

    async def test_forwarding_envelope_rejects_recovery_started_during_access(self):
        pins, _ = await self._pins()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="forwarding-mid-read")
        body_computed = False
        with self.assertRaises(RetentionError):
            async with self.kernel.forwarding_read(self.scope):
                body_computed = True
                self.assertEqual(await gate.begin(self.repository), "pending")
        self.assertTrue(body_computed)

    async def test_superseded_replay_cannot_commit_before_its_postcheck(self):
        pins, body = await self._pins()
        first = SQLiteRestoreReadiness(lambda: pins, recovery_id="replay-old")
        newer = SQLiteRestoreReadiness(lambda: pins, recovery_id="replay-new")
        await first.begin(self.repository)
        operator = self._operator()
        replay = operator._replay_verified_stream

        async def supersede(*args):
            await newer.begin(self.repository)
            return await replay(*args)

        with patch.object(operator, "_replay_verified_stream", supersede):
            with self.assertRaisesRegex(RetentionError, "generation_mismatch"):
                await first.replay(operator, io.BytesIO(body), reason="replay-race")
        async with self.repository.unit_of_work() as uow:
            self.assertEqual(await uow.purge_restore_count(self.scope), 0)
            self.assertEqual(await uow.purge_head(self.scope), 0)
        await newer.replay(operator, io.BytesIO(body), reason="replay-race")
        self.assertEqual(await newer.complete(self.repository), "ready")
        self.kernel.restore_readiness = newer
        await self._read_control()

    async def test_external_pin_change_after_receipt_write_rolls_back_replay(self):
        pins, body = await self._pins()
        original_pin = pins[self.scope]
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="replay-pin-race")
        await gate.begin(self.repository)
        uow_type = type(self.repository.unit_of_work())
        put = uow_type.purge_restore_put

        async def advance_pin(uow, *args):
            await put(uow, *args)
            pins[self.scope] = dict(original_pin, authority_id="replacement-authority")

        with patch.object(uow_type, "purge_restore_put", advance_pin):
            with self.assertRaisesRegex(RetentionError, "pin_changed"):
                await gate.replay(self._operator(), io.BytesIO(body), reason="pin-race")
        async with self.repository.unit_of_work() as uow:
            self.assertEqual(await uow.purge_restore_count(self.scope), 0)
        pins[self.scope] = original_pin
        await gate.replay(self._operator(), io.BytesIO(body), reason="pin-race")
        self.assertEqual(await gate.complete(self.repository), "ready")

    async def test_forget_rechecks_generation_inside_the_deletion_transaction(self):
        pins, _ = await self._pins()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="forget-race")
        original = self.repository.guarded_forget

        async def restore_before_delete(request):
            await gate.begin(self.repository)
            return await original(request)

        from agent_memory.domain import ForgetMode, ForgetRequest

        with patch.object(self.repository, "guarded_forget", restore_before_delete):
            with self.assertRaises(RetentionError):
                await self.kernel.forget(ForgetRequest(
                    self.scope, all_in_scope=True, mode=ForgetMode.ERASE,
                ))
        async with self.repository.unit_of_work() as uow:
            self.assertEqual(await uow.purge_head(self.scope), 0)
            self.assertEqual(await uow.retention_epoch(self.scope), 0)

    async def test_begin_cannot_recreate_a_missing_marker(self):
        _, pins, _ = await self._ready()
        async with self.repository.unit_of_work() as uow:
            await uow.run_sync(lambda db: db.execute("DELETE FROM retention_restore_state"))
        newer = SQLiteRestoreReadiness(lambda: pins, recovery_id="new")
        with self.assertRaisesRegex(RetentionError, "state_unavailable"):
            await newer.begin(self.repository)

    async def test_derived_only_partition_needs_a_pin(self):
        pins, body = await self._pins()
        other = MemoryScope(self.scope.tenant_id, session_id="derived-only")
        async with self.repository.unit_of_work() as uow:
            await uow.derived_put(other, "subscription_index", "scope", {"epoch": 1})
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id="incomplete")
        await gate.begin(self.repository)
        await gate.replay(self._operator(), io.BytesIO(body), reason="missing-partition")
        with self.assertRaisesRegex(RetentionError, "partition_not_pinned"):
            await gate.complete(self.repository)

    async def test_pin_loss_during_ingest_rolls_back_event(self):
        from agent_memory.domain import MemoryEvent

        _, pins, _ = await self._ready()
        uow_type = type(self.repository.unit_of_work())
        append = uow_type.append_event

        async def lose_pin(uow, event):
            await append(uow, event)
            pins.clear()

        event = MemoryEvent(self.scope, "user.message", "Interrupted write")
        with patch.object(uow_type, "append_event", lose_pin):
            with self.assertRaisesRegex(RetentionError, "pin_unavailable"):
                await self.kernel.ingest_event(event)
        async with self.repository.unit_of_work() as uow:
            self.assertIsNone(await uow.get_source_event(self.scope, event.id))

    async def test_legacy_gate_cannot_verify_or_replay_a_managed_store(self):
        _, pins, body = await self._ready()
        legacy = RestoreReadiness(lambda: pins)
        with self.assertRaisesRegex(RetentionError, "generation_mismatch"):
            await legacy.verify(self.repository, self.scope)
        with self.assertRaisesRegex(RetentionError, "generation_mismatch"):
            await legacy.replay(self._operator(), io.BytesIO(body), reason="native-restore-test")

    async def test_kernel_and_direct_gate_check_each_native_boundary_once(self):
        gate, _, _ = await self._ready()
        repo = self.repository
        for access in (gate.access(repo, self.scope), self.kernel.serving_access(self.scope)):
            with patch.object(repo, "guard_restore_state", wraps=repo.guard_restore_state) as check:
                async with access:
                    self.assertEqual(check.await_count, 1)
                self.assertEqual(check.await_count, 2)

    async def test_decision_write_uses_the_restored_kernel_gate(self):
        from agent_memory import MemoryUsage

        await self._ready()
        decision = await self.memory.record_decision("answer", memory_usage=MemoryUsage.NONE)
        self.assertTrue(await self.memory.feedback_status(decision.id, "decision"))
