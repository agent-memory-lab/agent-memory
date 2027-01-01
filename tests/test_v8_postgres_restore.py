"""Persistent restore barriers on real PostgreSQL, including physical old backups.

These tests exercise public kernel operations and independent connection pools.
Raw UoW access is used only by the recovery host and to inspect rollback evidence.
They are deliberately PostgreSQL-only; the matching SQLite contracts live in the
existing V8 restore tests.
"""

import asyncio
import io
import json
import sys
from contextlib import asynccontextmanager
from dataclasses import asdict, replace

import pytest
import test_atom_admission as base
from test_atom_extraction import AUTHORITY, POLICY
from test_purge_restore import backup_copy, erase, restorer

from agent_memory.consolidation.atom_extraction import AtomExtractionPipeline
from agent_memory.consolidation.extraction_rules import RuleBasedAtomAdapter
from agent_memory.domain import MemoryQuery
from agent_memory.kernel import MemoryKernel
from agent_memory.operations.restore_readiness import RestoreReadiness, native_restore_fence
from agent_memory.operations.retention import RetentionError
from agent_memory.providers import (
    MetadataClaimExtractor,
    ReciprocalRankFusionReranker,
    TrustedMemoryPolicy,
)


store = base.store
pytestmark = pytest.mark.parametrize("store", ["postgres"], indirect=True)
REASON = "postgres-native-restore-drill"


def gate_for(pins, recovery_id):
    # Import after the live-backend fixture has checked its dependencies and DSN.
    from agent_memory_postgres.restore_readiness import PostgresRestoreReadiness

    return PostgresRestoreReadiness(lambda: pins, recovery_id=recovery_id)


def kernel_for(repository, *, gate=None):
    return MemoryKernel(
        repository, MetadataClaimExtractor(), TrustedMemoryPolicy(),
        ReciprocalRankFusionReranker(), restore_readiness=gate,
    )


@asynccontextmanager
async def independent_repository(repository):
    """A new pool over the same schema, without reusing process-local gate state."""
    reopened = type(repository).from_dsn(repository.pool.conninfo, max_size=4)
    try:
        await reopened.initialize()
        yield reopened
    finally:
        await reopened.close()


async def export_streams(repository, scopes, clock):
    pins, streams = {}, {}
    for scope in scopes:
        stream = io.BytesIO()
        pins[scope] = await restorer(repository, scope, clock).export_stream(stream)
        streams[scope] = stream.getvalue()
    return pins, streams


async def replay_streams(gate, repository, streams, clock):
    receipts = {}
    for scope, body in streams.items():
        receipts[scope] = await gate.replay(
            restorer(repository, scope, clock), io.BytesIO(body), reason=REASON,
        )
    return receipts


async def ready(repository, kernel, scope, clock, *, recovery_id="recovery-one"):
    pins, streams = await export_streams(repository, [scope], clock)
    gate = gate_for(pins, recovery_id)
    assert await gate.begin(repository) == "pending"
    await replay_streams(gate, repository, streams, clock)
    assert await gate.complete(repository) == "ready"
    kernel.restore_readiness = gate
    return gate, pins, streams


async def data_counts(repository):
    async with repository.unit_of_work() as uow:
        counts = {}
        for table in ("events", "claims", "admission_records", "admission_versions"):
            cursor = await uow.connection.execute(
                "SELECT count(*) AS total FROM agent_memory_" + table
            )
            counts[table] = (await cursor.fetchone())["total"]
        return counts


async def ordinary_seed(kernel, scope, *, identity="orion-source"):
    event = base.source(scope, "Orion project research note", identity=identity)
    await kernel.ingest_event(event)
    return event


async def assert_orion(kernel, scope):
    bundle = await kernel.retrieve(MemoryQuery(scope, "Orion project"))
    assert any("Orion" in item.text for item in bundle.relevant_memories)


async def wait_for_advisory_waiter(repository, pid):
    for _ in range(100):
        async with repository.pool.connection() as observer:
            cursor = await observer.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_locks "
                "WHERE pid=%s AND locktype='advisory' AND NOT granted) AS waiting",
                (pid,),
            )
            if (await cursor.fetchone())["waiting"]:
                return
        await asyncio.sleep(0.01)
    pytest.fail("expected the connection to wait on a real PostgreSQL advisory lock")


def test_existing_ordinary_and_typed_behavior_before_recovery_is_unchanged(store):
    async def run():
        async with store() as (engine, kernel, scope, _):
            await ordinary_seed(kernel, scope)
            event = base.source(scope, idempotency="compatible-city")
            accepted = await kernel.admit_event(
                event, [base.atom()], authority=base.SELF, policy=base.POLICY,
            )
            duplicate = await engine.admit(
                event, [base.atom()], authority=base.SELF, policy=base.POLICY,
            )
            assert accepted.claim_ids and duplicate.duplicate
            assert duplicate.claim_ids == accepted.claim_ids
            adapter = RuleBasedAtomAdapter("alice")
            generated = await kernel.extract_event(
                base.source(scope, "我住在杭州。", identity="compatible-extraction"),
                pipeline=AtomExtractionPipeline(adapter, adapter),
                authority=AUTHORITY, policy=POLICY,
            )
            assert generated.processing_state == "completed" and generated.admission.claim_ids
            await assert_orion(kernel, scope)
            assert await kernel.get_state(scope)
            async with independent_repository(engine.repository) as reopened:
                await assert_orion(kernel_for(reopened), scope)

    asyncio.run(run())


def test_pending_blocks_open_ungated_reads_ordinary_writes_and_typed_duplicates(store):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            await ordinary_seed(kernel, scope)
            typed_event = base.source(scope, idempotency="typed-before-restore")
            await kernel.admit_event(
                typed_event, [base.atom()], authority=base.SELF, policy=base.POLICY,
            )
            pins, _ = await export_streams(repository, [scope], clock)
            gate = gate_for(pins, "pending")
            before = await data_counts(repository)
            assert await gate.begin(repository) == "pending"
            for operation in (
                lambda: kernel.retrieve(MemoryQuery(scope, "Orion project")),
                lambda: kernel.get_state(scope),
                lambda: kernel.get_state_at(scope, valid_at=base.at(2), known_at=base.at(2)),
                lambda: kernel.ingest_event(base.source(scope, identity="blocked-ordinary")),
                lambda: kernel.admit_event(
                    base.source(scope, identity="blocked-typed"), [base.atom()],
                    authority=base.SELF, policy=base.POLICY,
                ),
                # Exercise the native transaction fence without a kernel entry guard.
                lambda: engine.admit(
                    typed_event, [base.atom()], authority=base.SELF, policy=base.POLICY,
                ),
            ):
                with pytest.raises(RetentionError):
                    await operation()
            with pytest.raises(RetentionError):
                async with kernel.forwarding_read(scope):
                    pytest.fail("pending PostgreSQL must not enter a forwarding envelope")
            async with independent_repository(repository) as reopened:
                with pytest.raises(RetentionError):
                    await kernel_for(reopened).initialize()
            assert await data_counts(repository) == before

    asyncio.run(run())


def test_ready_reopen_requires_matching_generation_and_native_gate(store):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            await ordinary_seed(kernel, scope)
            _, pins, _ = await ready(repository, kernel, scope, clock)
            await assert_orion(kernel, scope)
            for rejected in (None, RestoreReadiness(lambda: pins), gate_for(pins, "wrong")):
                async with independent_repository(repository) as reopened:
                    restored = kernel_for(reopened, gate=rejected)
                    with pytest.raises(RetentionError):
                        await restored.initialize()
                    with pytest.raises(RetentionError):
                        await restored.retrieve(MemoryQuery(scope, "Orion project"))
            async with independent_repository(repository) as reopened:
                same = gate_for(pins, "recovery-one")
                restored = kernel_for(reopened, gate=same)
                await restored.initialize()
                assert await same.begin(reopened) == "ready"
                await assert_orion(restored, scope)
                async with restored.forwarding_read(scope):
                    await assert_orion(restored, scope)
                accepted = await restored.admit_event(
                    base.source(scope, identity="fresh-after-recovery"), [base.atom()],
                    authority=base.SELF, policy=base.POLICY,
                )
                assert accepted.claim_ids
                assert await restored.get_state(scope)

    asyncio.run(run())


def test_reinitialization_never_recreates_a_missing_persistent_marker(store):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            await ordinary_seed(kernel, scope)
            gate, pins, _ = await ready(repository, kernel, scope, clock)
            async with repository.unit_of_work() as uow:
                await uow.connection.execute("DELETE FROM agent_memory_retention_restore_state")
            with pytest.raises(RetentionError, match="state_unavailable"):
                await gate.verify(repository, scope)
            async with independent_repository(repository) as reopened:
                restored = kernel_for(reopened, gate=gate_for(pins, "recovery-one"))
                with pytest.raises(RetentionError, match="state_unavailable"):
                    await restored.initialize()
                with pytest.raises(RetentionError, match="state_unavailable"):
                    await restored.get_state(scope)
                with pytest.raises(RetentionError, match="state_unavailable"):
                    await gate_for(pins, "cannot-repair-corruption").begin(reopened)
                async with reopened.unit_of_work() as uow:
                    cursor = await uow.connection.execute(
                        "SELECT count(*) AS total FROM agent_memory_retention_restore_state"
                    )
                    assert (await cursor.fetchone())["total"] == 0

    asyncio.run(run())


def test_concurrent_same_id_is_idempotent_and_superseded_id_cannot_return(store):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            await ordinary_seed(kernel, scope)
            pins, streams = await export_streams(repository, [scope], clock)
            first, duplicate = gate_for(pins, "first"), gate_for(pins, "first")
            async with independent_repository(repository) as other:
                assert await asyncio.wait_for(
                    asyncio.gather(first.begin(repository), duplicate.begin(other)), timeout=10,
                ) == ["pending", "pending"]
                receipts = await replay_streams(first, repository, streams, clock)
                assert await replay_streams(duplicate, other, streams, clock) == receipts
                assert await first.complete(repository) == "ready"
                assert await duplicate.complete(other) == "ready"
                second = gate_for(pins, "second")
                assert await second.begin(other) == "pending"
                for operation in (
                    lambda: first.begin(repository), lambda: first.complete(repository),
                    lambda: first.verify(repository, scope),
                    lambda: replay_streams(first, repository, streams, clock),
                ):
                    with pytest.raises(RetentionError):
                        await operation()
                await replay_streams(second, other, streams, clock)
                assert await second.complete(other) == "ready"
                kernel.restore_readiness = second
                await assert_orion(kernel, scope)

    asyncio.run(run())


@pytest.mark.parametrize("other_erased", [False, True], ids=["event", "empty-purge-partition"])
def test_manifest_cannot_omit_another_native_partition(store, other_erased):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            other = replace(scope, user_id="bob", session_id="other")
            await ordinary_seed(kernel, scope)
            event = await ordinary_seed(kernel, other, identity="other-partition")
            if other_erased:
                await erase(kernel, other, event.id)
            pins, streams = await export_streams(repository, [scope, other], clock)
            incomplete = gate_for({scope: pins[scope]}, "incomplete-manifest")
            await incomplete.begin(repository)
            await replay_streams(incomplete, repository, {scope: streams[scope]}, clock)
            with pytest.raises(RetentionError, match="partition_not_pinned"):
                await incomplete.complete(repository)
            with pytest.raises(RetentionError):
                await kernel.get_state(scope)
            complete = gate_for(pins, "complete-manifest")
            await complete.begin(repository)
            await replay_streams(complete, repository, streams, clock)
            assert await complete.complete(repository) == "ready"
            kernel.restore_readiness = complete
            await assert_orion(kernel, scope)

    asyncio.run(run())


def test_completion_waits_for_every_pinned_stream(store):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            other = replace(scope, session_id="other")
            await ordinary_seed(kernel, scope)
            await ordinary_seed(kernel, other, identity="other-source")
            pins, streams = await export_streams(repository, [scope, other], clock)
            gate = gate_for(pins, "all-streams")
            with pytest.raises(RetentionError):
                await gate.complete(repository)
            await gate.begin(repository)
            await replay_streams(gate, repository, {scope: streams[scope]}, clock)
            with pytest.raises(RetentionError, match="not_ready"):
                await gate.complete(repository)
            await replay_streams(gate, repository, {other: streams[other]}, clock)
            assert await gate.complete(repository) == "ready"
            kernel.restore_readiness = gate
            await assert_orion(kernel, other)

    asyncio.run(run())


@pytest.mark.parametrize("metadata_table", ["derived_entries", "retention_heads"])
def test_content_free_metadata_partition_also_requires_an_external_pin(store, metadata_table):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            await ordinary_seed(kernel, scope)
            other = replace(scope, session_id="metadata-only")
            async with repository.unit_of_work() as uow:
                # Model a backed-up empty derived range/head. There is no event,
                # purge journal, or retention epoch to reveal this partition.
                if metadata_table == "derived_entries":
                    await uow.derived_put(other, "subscription_index", "scope", {"epoch": 1})
                else:
                    await uow.connection.execute(
                        "INSERT INTO agent_memory_retention_heads "
                        "VALUES (%s,'document','empty-head',1,'{}'::jsonb)",
                        (other.partition_key(),),
                    )
            # Do not export the omitted partition yet: export itself can create
            # metadata that would let a weaker coverage check find it by chance.
            pins, streams = await export_streams(repository, [scope], clock)
            incomplete = gate_for(pins, "missing-metadata-partition")
            await incomplete.begin(repository)
            await replay_streams(incomplete, repository, streams, clock)
            with pytest.raises(RetentionError, match="partition_not_pinned"):
                await incomplete.complete(repository)
            pins, streams = await export_streams(repository, [scope, other], clock)
            complete = gate_for(pins, "all-metadata-partitions")
            await complete.begin(repository)
            await replay_streams(complete, repository, streams, clock)
            assert await complete.complete(repository) == "ready"
            kernel.restore_readiness = complete
            await assert_orion(kernel, scope)

    asyncio.run(run())


def test_multiple_namespaces_with_clock_floor_complete_and_verify_without_deadlock(store):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            scopes = [replace(scope, namespace="beta"), replace(scope, namespace="alpha")]
            for index, owner in enumerate(scopes):
                await ordinary_seed(kernel, owner, identity=f"namespace-{index}")
            async with repository.unit_of_work() as uow:
                await uow.refresh_scheduler_observe_clock(scopes[0], now=clock[0].isoformat())
            pins, streams = await export_streams(repository, scopes, clock)
            assert all(pin["scheduler_clock_floor"] for pin in pins.values())
            gate = gate_for(pins, "multi-namespace")
            await gate.begin(repository)
            await replay_streams(gate, repository, streams, clock)
            assert await gate.complete(repository) == "ready"
            expected = await gate.verify(repository)
            async with independent_repository(repository) as other:
                # The same external manifest arrives in the reverse order.
                reverse = gate_for(dict(reversed(tuple(pins.items()))), "multi-namespace")
                actual = await asyncio.wait_for(
                    asyncio.gather(gate.verify(repository), reverse.verify(other)), timeout=10,
                )
                assert actual == [expected, expected]
            kernel.restore_readiness = gate
            for owner in scopes:
                await assert_orion(kernel, owner)
            # Recovery's special all-namespace lock path must not weaken the
            # ordinary scheduler's established lock-order restriction.
            async with repository.unit_of_work() as uow:
                await uow.refresh_scheduler_clock(scopes[0])
                with pytest.raises(ValueError, match="second namespace"):
                    await uow.refresh_scheduler_clock(scopes[1])

    asyncio.run(run())


def test_pending_survives_abrupt_process_exit_and_same_id_can_resume(store):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            await ordinary_seed(kernel, scope)
            pins, streams = await export_streams(repository, [scope], clock)
            script = """
import asyncio, json, os, sys
from agent_memory.domain import MemoryScope
from agent_memory_postgres.repository import PostgresMemoryRepository
from agent_memory_postgres.restore_readiness import PostgresRestoreReadiness

async def run():
    payload = json.load(sys.stdin)
    repository = PostgresMemoryRepository.from_dsn(payload['dsn'], max_size=2)
    await repository.initialize()
    scope = MemoryScope(**payload['scope'])
    gate = PostgresRestoreReadiness(
        lambda: {scope: payload['pin']}, recovery_id=payload['recovery_id'],
    )
    assert await gate.begin(repository) == 'pending'
    os._exit(23)

asyncio.run(run())
"""
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-c", script, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            try:
                _, stderr = await asyncio.wait_for(process.communicate(json.dumps({
                    "dsn": repository.pool.conninfo, "scope": asdict(scope),
                    "pin": pins[scope], "recovery_id": "crashed-process",
                }).encode()), timeout=20)
                assert process.returncode == 23, stderr.decode(errors="replace")
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            with pytest.raises(RetentionError):
                await kernel.get_state(scope)
            async with independent_repository(repository) as reopened:
                resumed = gate_for(pins, "crashed-process")
                assert await resumed.begin(reopened) == "pending"
                restored = kernel_for(reopened, gate=resumed)
                with pytest.raises(RetentionError):
                    await restored.initialize()
                await replay_streams(resumed, reopened, streams, clock)
                assert await resumed.complete(reopened) == "ready"
                await restored.initialize()
                await assert_orion(restored, scope)

    asyncio.run(run())


def test_real_old_backup_replays_atomically_before_becoming_readable(store, tmp_path):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            erased = await ordinary_seed(kernel, scope, identity="erase-after-backup")
            kept = await ordinary_seed(kernel, scope, identity="keep-after-backup")
            async with backup_copy(repository, tmp_path) as (backup, restored):
                await erase(kernel, scope, erased.id)
                pins, streams = await export_streams(repository, [scope], clock)
                gate = gate_for(pins, "physical-backup")
                assert await gate.begin(backup) == "pending"
                restored.restore_readiness = gate
                truncated = streams[scope].splitlines(keepends=True)[0]
                with pytest.raises(RetentionError):
                    await replay_streams(gate, backup, {scope: truncated}, clock)
                async with backup.unit_of_work() as uow:
                    assert await uow.purge_head(scope) == 0
                    assert await uow.get_source_event(scope, erased.id) is not None
                with pytest.raises(RetentionError):
                    await gate.complete(backup)
                with pytest.raises(RetentionError):
                    await restored.retrieve(MemoryQuery(scope, "Orion project"))
                await replay_streams(gate, backup, streams, clock)
                assert await gate.complete(backup) == "ready"
                await assert_orion(restored, scope)
                async with backup.unit_of_work() as uow:
                    assert await uow.get_source_event(scope, erased.id) is None
                    assert await uow.get_source_event(scope, kept.id) is not None

    asyncio.run(run())


def test_backup_missing_erased_revision_cannot_accept_journal_position_alone(store, tmp_path):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            prior = await ordinary_seed(kernel, scope, identity="old-source-revision")
            async with backup_copy(repository, tmp_path) as (backup, restored):
                newer = await ordinary_seed(kernel, scope, identity="unbacked-new-revision")
                await erase(kernel, scope, newer.id)
                pins, streams = await export_streams(repository, [scope], clock)
                gate = gate_for(pins, "missing-revision")
                await gate.begin(backup)
                restored.restore_readiness = gate
                await replay_streams(gate, backup, streams, clock)
                with pytest.raises(RetentionError, match="identity_missing"):
                    await gate.complete(backup)
                async with backup.unit_of_work() as uow:
                    assert await uow.purge_head(scope) == pins[scope]["head"]
                    assert await uow.get_source_event(scope, prior.id) is not None
                with pytest.raises(RetentionError):
                    await restored.retrieve(MemoryQuery(scope, "Orion project"))

    asyncio.run(run())


def test_superseded_gate_cannot_mutate_backup_after_stream_validation(
    store, tmp_path, monkeypatch,
):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            event = await ordinary_seed(kernel, scope)
            async with backup_copy(repository, tmp_path) as (backup, restored):
                await erase(kernel, scope, event.id)
                pins, streams = await export_streams(repository, [scope], clock)
                first, second = gate_for(pins, "replay-old"), gate_for(pins, "replay-new")
                await first.begin(backup)
                operator = restorer(backup, scope, clock)
                original, reached = operator._replay_verified_stream, []

                async def interleave(*args, **kwargs):
                    # Whole-stream signature and contents already passed. A new
                    # restore wins before the old replay opens its write UoW.
                    reached.append(True)
                    assert await second.begin(backup) == "pending"
                    return await original(*args, **kwargs)

                monkeypatch.setattr(operator, "_replay_verified_stream", interleave)
                with pytest.raises(RetentionError):
                    await first.replay(operator, io.BytesIO(streams[scope]), reason=REASON)
                assert reached == [True]
                async with backup.unit_of_work() as uow:
                    assert await uow.get_source_event(scope, event.id) is not None
                    assert await uow.purge_head(scope) == 0
                    assert await uow.purge_restore_count(scope) == 0
                monkeypatch.setattr(operator, "_replay_verified_stream", original)
                await second.replay(operator, io.BytesIO(streams[scope]), reason=REASON)
                assert await second.complete(backup) == "ready"
                restored.restore_readiness = second
                assert not (await restored.retrieve(MemoryQuery(scope, "Orion project"))).citations

    asyncio.run(run())


@pytest.mark.parametrize("intervention", ["first", "replacement", "ready-rebind"])
def test_inflight_result_is_invalidated_even_if_kernel_rebinds_to_new_ready_gate(
    store, monkeypatch, intervention,
):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            await ordinary_seed(kernel, scope)
            if intervention == "first":
                pins, streams = await export_streams(repository, [scope], clock)
            else:
                _, pins, streams = await ready(repository, kernel, scope, clock)
            newer = gate_for(pins, "new-physical-restore")
            computed, resume = asyncio.Event(), asyncio.Event()
            retrieve = kernel._retrieve

            async def paused(*args, **kwargs):
                result = await retrieve(*args, **kwargs)
                assert any("Orion" in item.text for item in result.relevant_memories)
                computed.set()
                await resume.wait()
                return result

            monkeypatch.setattr(kernel, "_retrieve", paused)
            task = asyncio.create_task(kernel.retrieve(MemoryQuery(scope, "Orion project")))
            try:
                await asyncio.wait_for(computed.wait(), timeout=10)
                assert await newer.begin(repository) == "pending"
                if intervention == "ready-rebind":
                    await replay_streams(newer, repository, streams, clock)
                    assert await newer.complete(repository) == "ready"
                    kernel.restore_readiness = newer
                resume.set()
                with pytest.raises(RetentionError):
                    await asyncio.wait_for(task, timeout=10)
            finally:
                resume.set()
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            if intervention == "ready-rebind":
                # The interrupted body is obsolete, while a new request succeeds.
                await assert_orion(kernel, scope)

    asyncio.run(run())


@pytest.mark.parametrize("interrupt_at", ["ordinary", "generator", "reviewer"])
def test_recovery_interrupts_real_generation_before_native_publication(
    store, monkeypatch, interrupt_at,
):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            pins, _ = await export_streams(repository, [scope], clock)
            gate = gate_for(pins, "generation-interrupted")
            before = await data_counts(repository)
            calls = []

            class Extractor(MetadataClaimExtractor):
                async def extract_with_report(self, event):
                    result = await super().extract_with_report(event)
                    calls.append("ordinary")
                    await gate.begin(repository)
                    return result

            class Adapter(RuleBasedAtomAdapter):
                async def generate_atoms(self, event):
                    generated = await super().generate_atoms(event)
                    assert generated
                    calls.append("generator")
                    if interrupt_at == "generator":
                        await gate.begin(repository)
                    return generated

                async def review_atoms(self, event, candidates):
                    reviews = await super().review_atoms(event, candidates)
                    assert reviews and all(r.faithfulness == "supported" for r in reviews)
                    calls.append("reviewer")
                    await gate.begin(repository)
                    return reviews

            with pytest.raises(RetentionError):
                if interrupt_at == "ordinary":
                    monkeypatch.setattr(kernel, "_extractor", Extractor())
                    await kernel.ingest_event(base.source(scope, identity="interrupted-source"))
                else:
                    adapter = Adapter("alice")
                    await kernel.extract_event(
                        base.source(scope, "我住在杭州。", identity="interrupted-source"),
                        pipeline=AtomExtractionPipeline(adapter, adapter),
                        authority=AUTHORITY, policy=POLICY,
                    )
            assert calls == {
                "ordinary": ["ordinary"], "generator": ["generator"],
                "reviewer": ["generator", "reviewer"],
            }[interrupt_at]
            assert await data_counts(repository) == before
            async with repository.unit_of_work() as uow:
                assert await uow.get_source_event(scope, "interrupted-source") is None

    asyncio.run(run())


def test_native_typed_fence_rechecks_after_kernel_entry_but_before_write(store, monkeypatch):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            pins, _ = await export_streams(repository, [scope], clock)
            gate = gate_for(pins, "typed-entry-race")
            before = await data_counts(repository)
            admit, interrupted = base.AdmissionEngine.admit, []

            async def interleave(current_engine, *args, **kwargs):
                if current_engine.repository is repository and not interrupted:
                    interrupted.append(True)
                    await gate.begin(repository)
                return await admit(current_engine, *args, **kwargs)

            # AdmissionEngine is entered only after MemoryKernel.serving_access
            # passed. The real admission transaction must independently reject.
            monkeypatch.setattr(base.AdmissionEngine, "admit", interleave)
            with pytest.raises(RetentionError):
                await kernel.admit_event(
                    base.source(scope, identity="racing-city", idempotency="racing-city"),
                    [base.atom()], authority=base.SELF, policy=base.POLICY,
                )
            assert interrupted == [True]
            assert await data_counts(repository) == before
            async with repository.unit_of_work() as uow:
                assert await uow.find_event_by_idempotency(scope, "racing-city") is None

    asyncio.run(run())


def test_forget_rechecks_native_generation_after_outer_kernel_guard(store, monkeypatch):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            repository = engine.repository
            event = await ordinary_seed(kernel, scope)
            pins, _ = await export_streams(repository, [scope], clock)
            gate = gate_for(pins, "forget-entry-race")
            before = await data_counts(repository)
            forget, interrupted = repository.guarded_forget, []

            async def interleave(*args, **kwargs):
                interrupted.append(True)
                await gate.begin(repository)
                return await forget(*args, **kwargs)

            monkeypatch.setattr(repository, "guarded_forget", interleave)
            with pytest.raises(RetentionError):
                await erase(kernel, scope, event.id)
            assert interrupted == [True]
            assert await data_counts(repository) == before
            async with repository.unit_of_work() as uow:
                assert await uow.get_source_event(scope, event.id) is not None
                assert await uow.purge_head(scope) == 0

    asyncio.run(run())


def test_recovery_begin_waits_for_real_native_transaction_commit(store, monkeypatch):
    async def run():
        async with store() as (engine, _, scope, clock):
            from agent_memory_postgres import restore_state

            repository = engine.repository
            pins, _ = await export_streams(repository, [scope], clock)
            gate = gate_for(pins, "serialized-recovery")
            acquiring = asyncio.Event()
            pid = []
            original_lock = restore_state.lock

            async def observed_lock(connection, *, exclusive=False):
                if exclusive:
                    pid.append(connection.info.backend_pid)
                    acquiring.set()
                # Observe entry; the actual PostgreSQL lock implementation runs.
                await original_lock(connection, exclusive=exclusive)

            monkeypatch.setattr(restore_state, "lock", observed_lock)
            task = None
            try:
                async with repository.unit_of_work() as uow:
                    await native_restore_fence(repository, uow)
                    await uow.append_event(base.source(scope, identity="commit-before-recovery"))
                    task = asyncio.create_task(gate.begin(repository))
                    await asyncio.wait_for(acquiring.wait(), timeout=10)
                    # Verify an actual server-side waiter instead of assuming a
                    # short scheduling delay means the recovery call is fenced.
                    await wait_for_advisory_waiter(repository, pid[0])
                    assert not task.done()
                assert await asyncio.wait_for(task, timeout=10) == "pending"
                async with repository.unit_of_work() as uow:
                    assert await uow.get_source_event(scope, "commit-before-recovery") is not None
                    with pytest.raises(RetentionError):
                        await native_restore_fence(repository, uow)
            finally:
                if task is not None:
                    if not task.done():
                        task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_repeatable_read_pool_rechecks_new_generation_after_lock_wait(store, monkeypatch):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            from agent_memory_postgres import restore_state
            from psycopg.conninfo import conninfo_to_dict, make_conninfo

            repository = engine.repository
            await ordinary_seed(kernel, scope)
            old, pins, _ = await ready(repository, kernel, scope, clock)
            newer = gate_for(pins, "isolation-new-generation")
            options = conninfo_to_dict(repository.pool.conninfo)
            options["options"] += r" -cdefault_transaction_isolation=repeatable\ read"
            reader = type(repository).from_dsn(make_conninfo(**options), max_size=4)
            written, release, acquiring = asyncio.Event(), asyncio.Event(), asyncio.Event()
            begin_task = guard_task = None
            pid = []
            original_begin, original_lock = restore_state.begin, restore_state.lock

            async def paused_begin(connection, generation):
                result = await original_begin(connection, generation)
                if generation == newer.recovery_generation:
                    written.set()
                    await release.wait()
                return result

            async def observed_lock(connection, *, exclusive=False):
                if not exclusive and asyncio.current_task() is guard_task:
                    pid.append(connection.info.backend_pid)
                    acquiring.set()
                await original_lock(connection, exclusive=exclusive)

            try:
                await reader.initialize()
                async with reader.pool.connection() as connection:
                    cursor = await connection.execute("SHOW default_transaction_isolation")
                    assert (await cursor.fetchone())["default_transaction_isolation"] == "repeatable read"
                monkeypatch.setattr(restore_state, "begin", paused_begin)
                monkeypatch.setattr(restore_state, "lock", observed_lock)
                begin_task = asyncio.create_task(newer.begin(repository))
                await asyncio.wait_for(written.wait(), timeout=10)
                guard_task = asyncio.create_task(reader.guard_restore_state(old.recovery_generation))
                await asyncio.wait_for(acquiring.wait(), timeout=10)
                await wait_for_advisory_waiter(repository, pid[0])
                release.set()
                assert await asyncio.wait_for(begin_task, timeout=10) == "pending"
                # REPEATABLE READ would otherwise keep the snapshot taken by the
                # waiting lock SELECT and accept the previous ready generation.
                with pytest.raises(RetentionError):
                    await asyncio.wait_for(guard_task, timeout=10)
            finally:
                release.set()
                tasks = [task for task in (begin_task, guard_task) if task is not None]
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await reader.close()

    asyncio.run(run())
