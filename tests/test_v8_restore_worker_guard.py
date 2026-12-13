"""Native recovery fences worker dispatch and the actual publication transaction."""

import asyncio
import io
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from agent_memory.consolidation.admission import AdmissionPolicy
from agent_memory.consolidation.admission_runtime import AdmissionEngine
from agent_memory.consolidation.atom_extraction import AtomExtractionPipeline
from agent_memory.consolidation.extraction_rules import RuleBasedAtomAdapter
from agent_memory.derived import FacetDefinition, ObservationService
from agent_memory.domain import MemoryEvent, MemoryScope, PredicateSpec, SourceAuthority
from agent_memory.operations.extraction_worker import (
    DurableAtomHandler,
    ExtractionQueue,
    processing_configuration_sha256,
)
from agent_memory.operations.memory_host import MemoryHost
from agent_memory.operations.publication_batches import PublicationPolicy
from agent_memory.operations.purge_restore import PurgeRestore
from agent_memory.operations.refresh_demand import ObservationRefreshProcessor, RefreshDemandQueue
from agent_memory.operations.refresh_host import RefreshHost
from agent_memory.operations.refresh_policy import RefreshPolicy
from agent_memory.operations.retention import DurableReceiver, RetentionError
from agent_memory.operations.sqlite_restore_readiness import SQLiteRestoreReadiness
from agent_memory.sqlite import SQLiteMemoryRepository


class RecordingRules(RuleBasedAtomAdapter):
    def __init__(self):
        super().__init__("alice")
        self.seen = []
        self.after_generate = None

    async def generate_atoms(self, event):
        self.seen.append(("generate", event.content))
        result = await super().generate_atoms(event)
        if self.after_generate is not None:
            await self.after_generate()
        return result

    async def review_atoms(self, event, candidates):
        self.seen.append(("review", event.content))
        return await super().review_atoms(event, candidates)


class RestoreWorkerGuardTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.repository = SQLiteMemoryRepository(self.home / "memory.db")
        await self.repository.initialize()
        self.scope = MemoryScope("restore-workers", user_id="alice", session_id="one")
        self.clock = [datetime.now(UTC)]
        self.rules = RecordingRules()
        self.pipeline = AtomExtractionPipeline(self.rules, self.rules)
        self.policy = AdmissionPolicy([PredicateSpec("home_city")])
        self.authority = SourceAuthority("alice", subjects=("alice",), predicates=("home_city",))

    def _host(self, *, gate=None, **kwargs):
        async def accept(uow, event):
            return True

        return MemoryHost(
            self.repository, self.scope, self.pipeline, self.policy, self.authority,
            on_accept=accept, clock=lambda: self.clock[0], restore_readiness=gate, **kwargs,
        )

    async def _queued(self, host=None):
        host = host or self._host()
        event = MemoryEvent(self.scope, "message", "我住在杭州", occurred_at=self.clock[0])
        receipt = await host.submit(event, request_id="queued-source", producer_id="trusted-host")
        return host, event, receipt

    def _operator(self):
        return PurgeRestore(
            self.repository, self.scope, authority_id="restore-test-authority",
            secret=b"restore-worker-test-secret-with-at-least-32-bytes", actor="recovery-host",
            clock=lambda: self.clock[0],
        )

    async def _pins(self):
        stream = io.BytesIO()
        pin = await self._operator().export_stream(stream)
        return {self.scope: pin}, stream.getvalue()

    async def _pending(self, recovery_id="pending-workers"):
        pins, _ = await self._pins()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id=recovery_id)
        self.assertEqual(await gate.begin(self.repository), "pending")
        return gate

    async def _ready(self, recovery_id="ready-workers"):
        pins, body = await self._pins()
        gate = SQLiteRestoreReadiness(lambda: pins, recovery_id=recovery_id)
        await gate.begin(self.repository)
        await gate.replay(self._operator(), io.BytesIO(body), reason="worker-restore-test")
        self.assertEqual(await gate.complete(self.repository), "ready")
        return gate

    async def _assert_no_extraction(self, host, event):
        async with self.repository.unit_of_work() as uow:
            self.assertIsNone(await uow.retention_head_get(self.scope, "interpretation", event.id))
            for row in await uow.retention_active(self.scope):
                self.assertNotEqual(row["status"], "completed")
                self.assertNotIn("prepared", row)
                self.assertNotIn("result", row)

    async def test_normal_host_processes_real_queued_source(self):
        host, event, _ = await self._queued()
        result = await host.run_once()
        self.assertEqual(result["extraction"]["completed"], 1)
        self.assertEqual(self.rules.seen, [("generate", event.content), ("review", event.content)])

    async def test_pending_host_initialize_preview_metrics_and_run_never_dispatch(self):
        host, event, _ = await self._queued()
        await self._pending()
        for call in (host.initialize, host.run_once, host.metrics, lambda: host.preview(event.id)):
            with self.assertRaises(RetentionError):
                await call()
        self.assertEqual(self.rules.seen, [])
        await self._assert_no_extraction(host, event)
        reopened = self._host()
        with self.assertRaises(RetentionError):
            await reopened.initialize()
        self.assertFalse(reopened._initialized)

    async def test_ready_still_requires_matching_gate_and_matching_host_can_extract(self):
        host, event, _ = await self._queued()
        gate = await self._ready()
        with self.assertRaises(RetentionError):
            await host.run_once()
        self.assertEqual(self.rules.seen, [])
        ready_host = self._host(gate=gate)
        self.assertEqual((await ready_host.run_once())["extraction"]["completed"], 1)
        self.assertEqual(self.rules.seen, [("generate", event.content), ("review", event.content)])

    async def test_direct_handler_without_gate_never_calls_generator_or_reviewer(self):
        host, event, _ = await self._queued()
        lease = await host.queue.claim("independent-worker", lease_seconds=120)
        await self._pending()
        handler = DurableAtomHandler(
            host.queue, self.pipeline, self.policy, self.authority, local_only=True,
        )
        with self.assertRaises(RetentionError):
            await handler(lease.task, lambda value: host.queue.checkpoint(lease, value))
        self.assertEqual(self.rules.seen, [])
        await self._assert_no_extraction(host, event)

    async def test_begin_during_generation_stops_review_and_checkpoint(self):
        host, event, _ = await self._queued()
        started, release = asyncio.Event(), asyncio.Event()

        async def paused():
            started.set()
            await release.wait()

        self.rules.after_generate = paused
        work = asyncio.create_task(host.run_once())
        try:
            await asyncio.wait_for(started.wait(), 5)
            await self._pending()
        finally:
            release.set()
        with self.assertRaises(RetentionError):
            await asyncio.wait_for(work, 5)
        self.assertEqual(self.rules.seen, [("generate", event.content)])
        await self._assert_no_extraction(host, event)

    async def _publication_race(self, *, batched):
        policy = PublicationPolicy(batch_size=1) if batched else None
        config = processing_configuration_sha256(
            self.pipeline, self.policy, self.authority, publication_policy=policy,
        )
        queue = ExtractionQueue(self.repository, self.scope, config, clock=lambda: self.clock[0])
        receiver = DurableReceiver(self.repository, clock=lambda: self.clock[0])
        event = MemoryEvent(self.scope, "message", "我住在杭州", occurred_at=self.clock[0])
        ticket = await receiver.issue_ticket(
            event, request_id="publication-race", producer_id="trusted-host",
            configuration_sha256=config,
        )
        await receiver.submit(
            event, ticket=ticket, producer_id="trusted-host", configuration_sha256=config,
        )
        lease = await queue.claim("publish-worker", lease_seconds=120)
        handler = DurableAtomHandler(
            queue, self.pipeline, self.policy, self.authority,
            local_only=True, publication_policy=policy,
        )
        started, release = asyncio.Event(), asyncio.Event()

        async def checkpoint(value):
            await queue.checkpoint(lease, value)
            started.set()
            await release.wait()

        work = asyncio.create_task(handler(lease.task, checkpoint))
        try:
            await asyncio.wait_for(started.wait(), 5)
            await self._pending()
        finally:
            release.set()
        with self.assertRaises(RetentionError):
            await asyncio.wait_for(work, 5)
        self.assertEqual(len(self.rules.seen), 2)
        async with self.repository.unit_of_work() as uow:
            self.assertIsNone(await uow.retention_head_get(self.scope, "interpretation", event.id))
            row = await uow.retention_get(self.scope, "request", lease.task.id)
            self.assertNotEqual(row["status"], "completed")
            self.assertNotIn("result", row)
            self.assertFalse(row["publication_manifest"]["closed"])
            self.assertEqual(row["publication_manifest"]["publication_commit_tokens"], [])
            self.assertNotIn("publications", row["publication_manifest"])

    async def test_begin_after_checkpoint_prevents_atomic_publication(self):
        await self._publication_race(batched=False)

    async def test_begin_after_checkpoint_prevents_batched_publication(self):
        await self._publication_race(batched=True)

    async def _refresh(self):
        service = ObservationService(
            self.repository, self.scope, AdmissionPolicy([PredicateSpec("locale")]),
            clock=lambda: self.clock[0],
        )
        await service.register(FacetDefinition("language", "alice", readers=("alice",)))
        processor = ObservationRefreshProcessor(service)
        queue = RefreshDemandQueue((processor,), clock=lambda: self.clock[0])
        await queue.configure("language", RefreshPolicy())
        requested = await queue.request("language", dedupe_key="queued-refresh", actor="alice")
        return queue, processor, requested

    async def _assert_no_refresh(self):
        async with self.repository.unit_of_work() as uow:
            for kind in ("revision", "head", "refresh_publication"):
                self.assertFalse(await uow.derived_records(self.scope, kind))
            requests = await uow.derived_records(self.scope, "refresh_demand")
            self.assertTrue(any(row["payload"]["requested"] for row in requests))

    async def test_independent_refresh_host_and_direct_apply_stop_before_snapshot(self):
        queue, processor, _ = await self._refresh()
        lease = await queue.claim("direct-refresh", lease_seconds=120)
        seen = []
        original = processor.snapshot

        async def snapshot(task):
            seen.append(task.id)
            return await original(task)

        processor.snapshot = snapshot
        await self._pending()
        with self.assertRaises(RetentionError):
            await RefreshHost(queue, worker_id="blocked-refresh").run_once()
        with self.assertRaises(RetentionError):
            await queue.apply(lease.task)
        self.assertEqual(seen, [])
        await self._assert_no_refresh()

    async def test_matching_ready_gate_allows_independent_refresh_host(self):
        queue, _, requested = await self._refresh()
        gate = await self._ready()
        with self.assertRaises(RetentionError):
            await RefreshHost(queue, worker_id="missing-gate").run_once()
        result = await RefreshHost(queue, worker_id="matching-gate", restore_readiness=gate).run_once()
        self.assertEqual(result.completed, 1)
        self.assertTrue((await queue.status(requested["target_id"], actor="alice"))["complete"])

    async def _refresh_publication_race(self, *, next_ready):
        queue, processor, _ = await self._refresh()
        gate = await self._ready("refresh-generation-1") if next_ready else None
        host = RefreshHost(queue, worker_id="racing-refresh", restore_readiness=gate)
        started, release = asyncio.Event(), asyncio.Event()
        original = processor.publish
        publications = []

        async def paused(task, snapshot, prepared):
            started.set()
            await release.wait()
            publications.append(task.id)
            return await original(task, snapshot, prepared)

        processor.publish = paused
        work = asyncio.create_task(host.run_once())
        try:
            await asyncio.wait_for(started.wait(), 5)
            if next_ready:
                host.restore_readiness = await self._ready("refresh-generation-2")
            else:
                await self._pending()
        finally:
            release.set()
        with self.assertRaises(RetentionError):
            await asyncio.wait_for(work, 5)
        # The real processor reached its write UoW; the in-transaction fence
        # rolls back revision/head writes instead of only rejecting delivery.
        self.assertEqual(len(publications), 1)
        await self._assert_no_refresh()

    async def test_begin_after_refresh_snapshot_rolls_back_actual_publication(self):
        await self._refresh_publication_race(next_ready=False)

    async def test_next_ready_generation_cannot_authorize_old_refresh_publication(self):
        await self._refresh_publication_race(next_ready=True)

    async def test_begin_during_verification_tool_prevents_publisher(self):
        from test_domain_verification import setup

        queue, identity, candidate, _, tool = await setup(
            AdmissionEngine(self.repository), self.scope, self.clock, self.home, value="Hangzhou",
        )
        host = self._host(verification=queue)
        started, release = asyncio.Event(), asyncio.Event()
        verify, publish = tool.verify, queue.publisher
        calls = []

        async def paused(row):
            calls.append("verify")
            result = await verify(row)
            started.set()
            await release.wait()
            return result

        async def counted(*args):
            calls.append("publish")
            return await publish(*args)

        tool.verify, queue.publisher = paused, counted
        work = asyncio.create_task(host.run_once())
        try:
            await asyncio.wait_for(started.wait(), 5)
            await self._pending()
        finally:
            release.set()
        with self.assertRaises(RetentionError):
            await asyncio.wait_for(work, 5)
        self.assertEqual(calls, ["verify"])
        async with self.repository.unit_of_work() as uow:
            self.assertEqual(await uow.get_admission_record(self.scope, candidate["id"]), candidate)
            task = await uow.derived_get(self.scope, "domain_verification_task", identity)
            self.assertNotEqual(task["state"], "completed")
