"""Ordinary retries must identify the same write on both native backends."""

import asyncio
from dataclasses import replace

import pytest

from agent_memory import ForgetMode, ForgetRequest, MemoryEvent
from agent_memory.adapters import AgentLifecycleContext, AgentMemoryAdapter
from agent_memory.kernel import MemoryKernel
from agent_memory.mcp import MCPMemoryTools, MCPRequestContext, MCPToolError, decode_mcp_error
from agent_memory.providers import ReciprocalRankFusionReranker, TrustedMemoryPolicy
from test_atom_admission import at, store  # noqa: F401


@pytest.mark.parametrize("mode", [ForgetMode.ARCHIVE, ForgetMode.ERASE])
def test_payload_identity_retries_and_forgetting(store, mode):
    async def run():
        async with store() as (_, kernel, scope, clock):
            event = MemoryEvent(
                scope, "user.message", "blue", idempotency_key="color",
                source_uri="one", metadata={"a": True, "b": ["x", "y"]},
            )
            first = await kernel.ingest_event(event)
            clock[0] = at(2)
            retry = replace(event, id="retry", occurred_at=at(2), ingested_at=at(2),
                            metadata={"b": ("x", "y"), "a": True})
            duplicate = await kernel.ingest_event(retry)
            assert duplicate.duplicate and duplicate.event_id == first.event_id
            for change in (
                {"content": "green"}, {"actor": "other"}, {"source_uri": "two"},
                {"event_type": "note"}, {"metadata": {"a": 1, "b": ["x", "y"]}},
                {"retention_class": "short"}, {"sensitivity": "private"}, {"schema_version": 99},
            ):
                # replace deliberately carries over the old digest.
                with pytest.raises(ValueError, match="event idempotency conflict"):
                    await kernel.ingest_event(replace(retry, **change))
            assert (await kernel.ingest_event(retry)).event_id == first.event_id
            other = replace(scope, session_id="other")
            assert not (await kernel.ingest_event(
                replace(event, scope=other, id="two", content="green", content_hash="")
            )).duplicate
            await kernel.forget(ForgetRequest(scope, (first.event_id,), mode=mode))
            for text in ("blue", "green"):
                with pytest.raises(ValueError, match="forgotten|deleted source identity"):
                    await kernel.ingest_event(replace(retry, content=text))

    asyncio.run(run())


def test_competing_commit_during_extraction_checks_the_same_key_again(store):
    async def run():
        async with store() as (engine, writer, scope, _):
            class Extractor:
                calls = 0

                async def extract(self, event):
                    self.calls += 1
                    await writer.ingest_event(replace(event, id="winner", content="red", content_hash=""))
                    return ()

            extractor = Extractor()
            kernel = MemoryKernel(engine.repository, extractor, TrustedMemoryPolicy(),
                                  ReciprocalRankFusionReranker())
            event = MemoryEvent(scope, "user.message", "blue", idempotency_key="color")
            for _ in range(2):
                with pytest.raises(ValueError, match="event idempotency conflict"):
                    await kernel.ingest_event(event)
            assert extractor.calls == 1
            assert (await writer.ingest_event(replace(event, content="red"))).event_id == "winner"

    asyncio.run(run())


def test_mcp_conflict_has_an_explicit_code_without_user_content(store):
    async def run():
        async with store() as (_, kernel, scope, _):
            tools, ctx = MCPMemoryTools(kernel), MCPRequestContext(scope)
            args = dict(event_type="user.message", content="blue", idempotency_key="private-key")
            first = await tools.call_tool("memory_ingest", args, ctx)
            with pytest.raises(MCPToolError) as conflict:
                await tools.call_tool("memory_ingest", dict(args, content="green"), ctx)
            assert decode_mcp_error(conflict.value.to_transport()) == {
                "code": "idempotency_conflict", "field": "idempotency_key",
                "message": "event idempotency conflict",
            }
            same = await tools.call_tool("memory_ingest", args, ctx)
            assert same["duplicate"] and same["event_id"] == first["event_id"]

    asyncio.run(run())


def test_tool_projection_replay_must_still_match_the_actual_observation(store):
    async def run():
        async with store() as (_, kernel, scope, _):
            adapter = AgentMemoryAdapter(kernel)
            ctx = AgentLifecycleContext(scope, "run", "turn")
            args = dict(tool_call_id="call", tool_name="lookup", arguments={}, success=True)
            first = await adapter.after_tool(ctx, result="blue", **args)
            retry = await adapter.after_tool(ctx, result="blue", evidence_text="Blue item.", **args)
            assert retry.duplicate and retry.event_id == first.event_id
            with pytest.raises(ValueError, match="event idempotency conflict"):
                await adapter.after_tool(ctx, result="green", **args)

    asyncio.run(run())


def test_equal_json_numbers_survive_backend_round_trip(store):
    async def run():
        async with store() as (_, kernel, scope, _):
            event = MemoryEvent(scope, "note", "blue", metadata={"scale": [1e20]},
                                idempotency_key="units")
            first = await kernel.ingest_event(event)
            retry = await kernel.ingest_event(replace(event, id="retry"))
            assert retry.duplicate and retry.event_id == first.event_id

    asyncio.run(run())
