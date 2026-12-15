"""V8-25b1: deletion selection is exclusive, including native entry points."""
import asyncio
from dataclasses import replace

import pytest

from agent_memory import ForgetMode, ForgetRequest, MemoryEvent, ScopeLevel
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

            targeted = await kernel.forget(ForgetRequest(
                scope, (records[0].id,), mode=mode,
            ))
            assert targeted.affected_events == 1
            assert not await live(records[0])
            for event in records[1:]:
                assert await live(event)

            await kernel.forget(ForgetRequest(scope, all_in_scope=True, mode=mode))
            assert not await live(records[1])
            assert await live(records[2])
            assert await live(records[3])

    asyncio.run(run())
