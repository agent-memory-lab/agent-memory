"""The host, embedded MCP and remote SDK must share event identity and read scope."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from agent_memory import AgentMemory, ConsolidationResult, MCPRequestContext, MemoryLimits
from agent_memory.domain import MemoryProposal, ScopeLevel
from agent_memory.extensions.registry import PluginError, PluginErrorCode
from agent_memory.retrieval.fact_lookup import FactGroup
from agent_memory.serialization import to_jsonable
from agent_memory_sdk import EmbeddedMemoryClient, MCPMemoryClient, MemoryClientError


def test_native_and_sdk_retries_consolidation_and_erase(tmp_path):
    async def run():
        async with AgentMemory.local(tmp_path / "sdk.db") as runtime:
            ctx = MCPRequestContext(runtime.scope, actor="host")
            client = EmbeddedMemoryClient.from_runtime(runtime, ctx)
            legacy = EmbeddedMemoryClient(runtime.provider, ctx)
            first = await client.observe("Cobalt", idempotency_key="key")
            source = first["event_id"]
            ordinary = await runtime.observe("Cobalt", actor=ctx.actor, idempotency_key="key")
            assert ordinary.duplicate and ordinary.event_id == source
            retry = await legacy.observe("Cobalt", idempotency_key="key")
            assert retry["duplicate"] and retry["event_id"] == source
            for sdk in (client, legacy):
                with pytest.raises(MemoryClientError) as conflict:
                    await sdk.observe("Amber", idempotency_key="key")
                assert conflict.value.code == "idempotency_conflict"

            claim = MemoryProposal(runtime.scope, "color", "Cobalt", "Cobalt", (source,), 0,
                                   actor=ctx.actor)
            batch = ConsolidationResult(claims=(claim,))
            with pytest.raises(MemoryClientError, match="trusted runtime"):
                await legacy.consolidate(batch)
            with pytest.raises(MemoryClientError, match="actor mismatch"):
                await client.consolidate(
                    ConsolidationResult(claims=(replace(claim, actor="other"),))
                )
            foreign = replace(runtime.scope, session_id="another")
            with pytest.raises(MemoryClientError, match="invalid runtime request"):
                await client.consolidate(ConsolidationResult(claims=(
                    claim, replace(claim, scope=foreign),
                )))
            assert not await runtime.state()
            committed = await client.consolidate(batch)
            assert committed == to_jsonable(await runtime.consolidate(batch))
            answer = await client.recall("Cobalt")
            assert answer["current_state"][0]["id"] == committed[0]["claim_id"]
            assert answer["citations"] == to_jsonable((await runtime.recall("Cobalt")).citations)

            with pytest.raises(MemoryClientError, match="authorized request context"):
                await client.forget(memory_ids=[source], mode="erase")
            owner = EmbeddedMemoryClient.from_runtime(runtime, replace(ctx, can_erase=True))
            assert (await owner.forget(memory_ids=[source], mode="erase"))["affected_events"] >= 1
            assert not (await client.recall("Cobalt"))["current_state"]
            with pytest.raises(MemoryClientError, match="invalid runtime request"):
                await client.consolidate(batch)

    asyncio.run(run())


def test_sdk_runtime_binding_preserves_limits_and_history_routing(tmp_path):
    async def run():
        pipeline = AsyncMock()
        runtime = AgentMemory.local(
            tmp_path / "read.db", limits=MemoryLimits(
                max_event_characters=20, max_recall_items=2, max_context_tokens=128
            ), recall_pipeline=pipeline,
            fact_questions={"color": FactGroup(ScopeLevel.SESSION, claim_key="color")},
        )
        ctx = MCPRequestContext(runtime.scope)
        foreign = replace(runtime.scope, session_id="other")
        with pytest.raises(ValueError, match="scope"):
            EmbeddedMemoryClient.from_runtime(runtime, MCPRequestContext(foreign))
        client = EmbeddedMemoryClient.from_runtime(runtime, ctx)
        await client.initialize()
        async with runtime:
            with pytest.raises(MemoryClientError, match="invalid runtime request"):
                await client.observe("x" * 21)
            when = datetime(2020, 1, 1, tzinfo=UTC)
            await runtime.remember_fact("color", "blue", valid_from=when, idempotency_key="fact")
            direct = await client.recall("color")
            assert direct["current_state"][0]["value"] == "blue"
            past = await client.recall("colors", valid_at=when, known_at=when)
            assert not past["current_state"]
            assert (await client.retrieve("color"))["current_state"] == direct["current_state"]
            past = await client.retrieve(
                "colors", valid_at=when.isoformat(), known_at=when.isoformat()
            )
            assert not past["current_state"]
            with pytest.raises(MemoryClientError, match="timezone"):
                await client.retrieve("colors", known_at="2026-02-03")
            with pytest.raises(MemoryClientError, match="budget"):
                await client.retrieve("colors", token_budget=0)
            for channels in ([], ["semantic"]):
                with pytest.raises(MemoryClientError) as unsupported:
                    await client.retrieve("colors", channels=channels)
                assert unsupported.value.code == "unsupported_capability"
                assert unsupported.value.field == "channels"
            pipeline.retrieve.assert_not_called()

            async def retrieve(query, state):
                assert query.scope == ctx.scope
                assert (query.limit, query.token_budget) == (2, 128)
                return await runtime.provider.retrieve(query)

            pipeline.retrieve.side_effect = retrieve
            await client.recall("ordinary", limit=20, token_budget=4096)
            await client.retrieve("ordinary", limit=20, token_budget=4096)
            assert pipeline.retrieve.await_count == 2
            pipeline.retrieve.side_effect = PluginError(
                "private model endpoint", code=PluginErrorCode.PLUGIN_LOAD_FAILED
            )
            with pytest.raises(MemoryClientError) as failed:
                await client.recall("ordinary")
            assert failed.value.code == "plugin_load_failed"
            assert "private" not in str(failed.value)
            pipeline.retrieve.side_effect = RuntimeError("private model endpoint")
            with pytest.raises(MemoryClientError) as failed:
                await client.retrieve("ordinary")
            assert failed.value.code == "runtime_error"
            assert "private" not in str(failed.value)
            pipeline.retrieve.side_effect = asyncio.CancelledError()
            with pytest.raises(asyncio.CancelledError):
                await client.retrieve("ordinary")

            async def change_scope(query, state):
                runtime.scope = foreign
                return await retrieve(query, state)

            pipeline.retrieve.side_effect = change_scope
            with pytest.raises(MemoryClientError, match="binding changed"):
                await client.recall("ordinary")
            with pytest.raises(MemoryClientError, match="binding changed"):
                await client.forget(all_in_scope=True)

    asyncio.run(run())


def test_legacy_names_share_runtime_write_limits_actor_and_state_cap(tmp_path):
    async def run():
        limits = MemoryLimits(max_event_characters=12, max_metadata_bytes=160,
                              max_claims_per_event=1, max_state_claims=1)
        async with AgentMemory.local(tmp_path / "legacy.db", limits=limits) as runtime:
            ctx = MCPRequestContext(runtime.scope, actor="host")
            bound = EmbeddedMemoryClient.from_runtime(runtime, ctx)
            plain = EmbeddedMemoryClient(runtime.provider, ctx)
            one = {"key": "a", "value": "one", "text": "one"}
            two = {"key": "b", "value": "two", "text": "two"}
            for text, metadata in (
                ("x" * 13, {}), ("one", {"large": "x" * 161}),
                ("one two", {"claims": [one, two]}),
            ):
                with pytest.raises(MemoryClientError) as failure:
                    await bound.ingest("test", text, metadata=metadata, idempotency_key="key")
                assert failure.value.code == "invalid_request"
            for claim in (one, two):
                options = dict(metadata={"claims": [claim]}, idempotency_key=claim["key"])
                receipt = await bound.ingest("test", claim["text"], **options)
                retry = await plain.ingest("test", claim["text"], **options)
                assert retry["duplicate"] and receipt["event_id"] == retry["event_id"]
            assert len((await plain.get_state())["current_state"]) == 2
            state = (await bound.get_state())["current_state"]
            assert len(state) == 1
            assert state == to_jsonable(await runtime.state())

    asyncio.run(run())


def test_remote_sdk_uses_existing_tools_and_serializes_both_times():
    async def run():
        client = object.__new__(MCPMemoryClient)
        client._call = AsyncMock(return_value={})
        await client.observe("note", idempotency_key="key", source_uri="host")
        client._call.assert_awaited_once_with("memory_ingest", {
            "event_type": "agent.memory", "content": "note", "metadata": {},
            "idempotency_key": "key", "source_uri": "host",
        })
        valid, known = datetime(2020, 2, 1, tzinfo=UTC), datetime(2020, 3, 1, tzinfo=UTC)
        await client.recall("note", valid_at=valid, known_at=known, limit=2, token_budget=80)
        client._call.assert_awaited_with("memory_retrieve", {
            "text": "note", "limit": 2, "token_budget": 80,
            "valid_at": valid.isoformat(), "known_at": known.isoformat(),
        })
        assert not hasattr(client, "consolidate")

    asyncio.run(run())


def test_mcp_server_and_native_runtime_share_the_observation(tmp_path):
    mcp = pytest.importorskip("agent_memory_mcp")

    async def run():
        async with AgentMemory.local(tmp_path / "remote.db") as runtime:
            ctx = MCPRequestContext(runtime.scope)
            server = mcp.create_server(runtime.provider, mcp.StaticIdentityResolver(ctx))
            async with MCPMemoryClient(server) as client:
                options = dict(idempotency_key="entry-1", source_uri="host")
                receipt = await client.observe("Cobalt", **options)
                retry = await runtime.observe("Cobalt", **options)
                assert retry.duplicate and retry.event_id == receipt["event_id"]
                native = await runtime.recall("Cobalt")
                assert native.citations
                assert (await client.recall("Cobalt"))["citations"] == to_jsonable(native.citations)
                with pytest.raises(MemoryClientError):
                    await client.forget(memory_ids=[retry.event_id], mode="erase")
                assert (await runtime.recall("Cobalt")).citations == native.citations

    asyncio.run(run())
