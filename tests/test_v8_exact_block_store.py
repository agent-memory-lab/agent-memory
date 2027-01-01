"""The block endpoint may enter the native cascade only for an exact block."""

import asyncio
import inspect
import json
from dataclasses import replace

import pytest

from agent_memory import (
    DecisionRecord, ForgetMode, ForgetRequest, MemoryBlock, MemoryEvent, MemoryUsage,
)
from test_artifact_erasure import artifact_store, write_artifacts  # noqa: F401


async def journal(repo, scope):
    async with repo.unit_of_work() as uow:
        return await uow.purge_head(scope)


def test_block_guard_fences_partitions_kinds_and_duplicate_requests(artifact_store):
    async def run():
        async with artifact_store() as (kernel, parent, execute):
            repo = kernel._repository
            child = replace(parent, session_id="child")
            event = MemoryEvent(parent, "user.message", "Source")
            await kernel.ingest_event(event)
            block, episode, procedure = await write_artifacts(kernel, parent, (event.id,))
            assert await kernel.read_block(child, block.id)
            for scope, target in ((child, block.id), (parent, event.id), (parent, episode.id),
                                  (parent, procedure.id), (parent, "missing")):
                request = ForgetRequest(scope, (target,), mode=ForgetMode.ERASE)
                receipt = await repo.guarded_forget_block(request)
                assert not (receipt.affected_events or receipt.affected_claims or receipt.affected_artifacts)
                assert await journal(repo, scope) == 0
            for ids, whole in (((block.id, event.id), False), ((), True)):
                with pytest.raises(ValueError):
                    await repo.guarded_forget_block(ForgetRequest(parent, ids, whole))
            assert await journal(repo, parent) == 0
            request = ForgetRequest(parent, (block.id,))
            assert (await repo.guarded_forget_block(request)).affected_artifacts == 1
            assert not await kernel.read_block(parent, block.id)
            assert (await repo.guarded_forget_block(request)).affected_artifacts == 0
            assert await journal(repo, parent) == 1
            request = replace(request, mode=ForgetMode.ERASE)
            assert (await repo.guarded_forget_block(request)).affected_artifacts == 1
            assert (await repo.guarded_forget_block(request)).affected_artifacts == 0
            assert await journal(repo, parent) == 2
            assert not await execute("SELECT id FROM artifacts WHERE id=?", (block.id,))
            assert await execute("SELECT id FROM events WHERE id=?", (event.id,))
            assert await execute("SELECT id FROM artifacts WHERE id=?", (episode.id,))
            assert await execute("SELECT id FROM artifacts WHERE id=?", (procedure.id,))

    asyncio.run(run())


@pytest.mark.parametrize("mode", [ForgetMode.ARCHIVE, ForgetMode.ERASE])
def test_block_guard_refuses_ambiguous_event_id_without_journaling(artifact_store, mode):
    async def run():
        async with artifact_store() as (kernel, scope, execute):
            repo = kernel._repository
            source = MemoryEvent(scope, "user.message", "source")
            other = MemoryEvent(scope, "user.message", "independent")
            await kernel.ingest_event(source)
            await kernel.ingest_event(other)
            block = await kernel.write_block(
                MemoryBlock(scope, "Title", "Text", (source.id,), id=other.id)
            )
            result = await repo.guarded_forget_block(ForgetRequest(scope, (block.id,), mode=mode))
            assert not (result.affected_events or result.affected_artifacts or result.affected_claims)
            assert await journal(repo, scope) == 0
            for table in ("events", "artifacts"):
                assert await execute(
                    f"SELECT id FROM {table} WHERE id=? AND archived_at IS NULL", (other.id,)
                )

    asyncio.run(run())


def test_erasure_rolls_back_and_only_one_competing_retry_commits(artifact_store, monkeypatch):
    async def run():
        async with artifact_store() as (kernel, scope, execute):
            repo = kernel._repository
            source = MemoryEvent(scope, "user.message", "source")
            await kernel.ingest_event(source)
            block = await kernel.write_block(MemoryBlock(scope, "Profile", "Blue", (source.id,)))
            decision = DecisionRecord(scope, "Blue", (block.id,), memory_usage=MemoryUsage.CONFIRMED)
            await kernel.record_decision(decision)
            request = ForgetRequest(scope, (block.id,), mode=ForgetMode.ERASE)
            original = repo._forget_on_connection

            def sync_fault(*args):
                original(*args)
                raise RuntimeError("before commit")

            async def async_fault(*args):
                await original(*args)
                raise RuntimeError("before commit")

            with monkeypatch.context() as patch:
                fault = async_fault if inspect.iscoroutinefunction(original) else sync_fault
                patch.setattr(repo, "_forget_on_connection", fault)
                with pytest.raises(RuntimeError, match="before commit"):
                    await repo.guarded_forget_block(request)
            assert await kernel.read_block(scope, block.id)
            assert await journal(repo, scope) == 0
            results = await asyncio.gather(*(repo.guarded_forget_block(request) for _ in range(2)))
            assert sorted(r.affected_artifacts for r in results) == [0, 1]
            assert await journal(repo, scope) == 1
            assert not await kernel.read_block(scope, block.id)
            rows = await execute("SELECT payload_json FROM evolution_records WHERE id=?", (decision.id,))
            payload = rows[0]["payload_json"]
            assert (json.loads(payload) if isinstance(payload, str) else payload)["redacted"] is True

    asyncio.run(run())
