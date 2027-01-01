"""V8-25b1: deletion selection is exclusive, including native entry points."""
import asyncio
from dataclasses import replace

import pytest

from agent_memory import ForgetMode, ForgetRequest, MemoryEvent, MemoryScope, ScopeLevel
from agent_memory.unified_memory import PendingMemoryDeletion, UnifiedMemory
from test_atom_admission import store  # noqa: F401


@pytest.mark.parametrize("mode", [ForgetMode.ARCHIVE, ForgetMode.ERASE])
def test_delete_selector_cannot_silently_expand_to_full_partition(store, mode):
    async def run():
        async with store() as (engine, kernel, scope, _):
            repo = engine.repository
            parent = scope.project(ScopeLevel.TENANT)
            other = replace(scope, session_id="another")
            records = (
                MemoryEvent(scope, "note", "first independent source"),
                MemoryEvent(scope, "note", "second independent source"),
                MemoryEvent(parent, "note", "parent independent source"),
                MemoryEvent(other, "note", "other independent source"),
            )
            for event in records:
                await kernel.ingest_event(event)

            async def live(event):
                async with repo.unit_of_work() as uow:
                    return await uow.get_source_event(event.scope, event.id) is not None

            with pytest.raises(ValueError, match="not both"):
                await kernel.forget(ForgetRequest(
                    scope, (records[0].id,), all_in_scope=True, mode=mode,
                ))
            with pytest.raises(ValueError, match="is required"):
                await kernel.forget(ForgetRequest(scope, mode=mode))
            for event in records:
                assert await live(event)

            # A caller-owned list must not change the authorized target after
            # request construction, including across the kernel's async boundary.
            mutable_ids = [records[0].id]
            request = ForgetRequest(scope, mutable_ids, all_in_scope=False, mode=mode)
            mutable_ids[:] = [records[1].id]
            assert request.memory_ids == (records[0].id,)
            targeted = await kernel.forget(request)
            assert targeted.affected_events == 1
            assert not await live(records[0])
            for event in records[1:]:
                assert await live(event)

            mutable_empty = []
            whole_scope = ForgetRequest(scope, mutable_empty, all_in_scope=True, mode=mode)
            mutable_empty.append(records[2].id)
            assert whole_scope.memory_ids == ()
            await kernel.forget(whole_scope)
            assert not await live(records[1])
            assert await live(records[2])
            assert await live(records[3])

    asyncio.run(run())


@pytest.mark.parametrize("flag", [None, 0, 1, 1.0, "0", "false"])
def test_scope_selector_requires_an_explicit_boolean(flag):
    scope = MemoryScope("selector")
    for ids in ((), ("one",)):
        with pytest.raises(ValueError, match="all_in_scope must be a boolean"):
            ForgetRequest(scope, ids, all_in_scope=flag)


@pytest.mark.parametrize("ids", ["source", {"source"}, {"source": 1}, None, (1,), (["source"],)])
def test_delete_selector_rejects_non_string_or_ambiguous_id_containers(ids):
    scope = MemoryScope("selector")
    with pytest.raises(ValueError, match="memory_ids"):
        ForgetRequest(scope, ids)


def test_ambiguous_request_never_starts_or_expands_a_pending_deletion(tmp_path):
    async def run():
        scope = MemoryScope("selector")
        memory = UnifiedMemory.local(tmp_path / "core.db", scope)
        await memory.initialize()
        try:
            with pytest.raises(ValueError, match="not both"):
                await memory.forget_sources(("one",), all_in_scope=True)
            with pytest.raises(ValueError, match="must be a boolean"):
                await memory.forget_sources(all_in_scope="0")
            assert await memory.journal.pending(scope) is None

            # A legacy mixed request must remain pending for explicit resolution.
            legacy = dict(ids=["one"], all_in_scope=True, mode="erase", targets=[])
            await memory.journal.begin(scope, legacy)
            with pytest.raises(ValueError, match="not both"):
                await memory.resume_deletion()
            assert await memory.journal.pending(scope) == legacy
            with pytest.raises(PendingMemoryDeletion):
                await memory.recall("one")
        finally:
            await memory.close()

    asyncio.run(run())
