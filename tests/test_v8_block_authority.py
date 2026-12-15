"""Transport contracts for typed, exact-partition block operations."""

import asyncio
from dataclasses import replace

import pytest

from agent_memory import (
    DeletionAuditService, MCPMemoryTools, MCPRequestContext, MCPToolError,
    MemoryEvent, SQLiteDeletionAuditSink,
)
from agent_memory.domain import MemoryCapabilities, ScopeLevel
from test_atom_admission import store  # noqa: F401
from test_registered_fact_lookup import configured


def tools_for(engine, auditor=None):
    kernel = configured(engine.repository, {}, capabilities=MemoryCapabilities(memory_blocks=True))
    return MCPMemoryTools(kernel, deletion_auditor=auditor)


async def write_args(kernel, scope, level):
    event = MemoryEvent(scope, "user.message", "local test")
    await kernel.ingest_event(event)
    return dict(title="title", content="local test", event_ids=[event.id], scope_level=level.value)


def test_visible_parent_block_cannot_be_removed_from_a_child(store, tmp_path):
    async def run():
        async with store() as (engine, kernel, scope, _):
            service = DeletionAuditService(
                SQLiteDeletionAuditSink(tmp_path / "audit.db"), secret=b"synthetic-secret-" * 3,
            )
            tools = tools_for(engine, service)
            parent = scope.project(ScopeLevel.TENANT)
            args = await write_args(kernel, parent, ScopeLevel.TENANT)
            owner = MCPRequestContext(parent, can_erase=True)
            child = MCPRequestContext(scope, can_erase=True)
            saved = await tools.call_tool("memory_block_write", args, owner)
            selector = {"block_id": saved["block"]["id"]}
            assert (await tools.call_tool("memory_block_read", selector, child))["block"]
            erase = dict(selector, mode="erase")
            miss = await tools.call_tool("memory_block_forget", erase, child)
            assert miss["affected_artifacts"] == 0 and miss["outcome"] == "not_applied"
            assert miss["audit"]["status"] == "not_applied"
            assert (await tools.call_tool("memory_block_read", selector, owner))["block"]
            report = await service.report(scope)
            assert report.integrity_verified and report.status_counts["not_applied"] == 1
            assert report.status_counts["succeeded"] == 0
            hit = await tools.call_tool("memory_block_forget", erase, owner)
            assert hit["outcome"] == "applied" and hit["affected_artifacts"] == 1
            assert hit["audit"]["status"] == "succeeded"
            assert not (await tools.call_tool("memory_block_read", selector, owner))["block"]
            retry = await tools.call_tool("memory_block_forget", erase, owner)
            assert retry["outcome"] == "not_applied"
            assert (await service.report(parent)).integrity_verified

    asyncio.run(run())


def test_block_selector_must_not_delete_an_event_or_confirm_a_miss(store):
    async def run():
        async with store() as (engine, kernel, scope, _):
            tools = tools_for(engine)
            args = await write_args(kernel, scope, ScopeLevel.SESSION)
            context = MCPRequestContext(scope, can_erase=True)
            for identity in (args["event_ids"][0], "missing"):
                result = await tools.call_tool(
                    "memory_block_forget", {"block_id": identity, "mode": "erase"}, context,
                )
                assert result["affected_events"] == result["affected_artifacts"] == 0
                assert result["outcome"] == "not_applied"
            saved = await tools.call_tool("memory_block_write", args, context)
            selector = {"block_id": saved["block"]["id"]}
            for mode, outcome in (("archive", "applied"), ("archive", "not_applied"),
                                  ("erase", "applied"), ("erase", "not_applied")):
                result = await tools.call_tool("memory_block_forget", dict(selector, mode=mode), context)
                assert result["outcome"] == outcome
                assert result["affected_artifacts"] == int(outcome == "applied")

    asyncio.run(run())


def test_shared_block_writes_require_a_host_grant_for_that_level(store):
    async def run():
        async with store() as (engine, kernel, scope, _):
            tools = tools_for(engine)
            tenant = scope.project(ScopeLevel.TENANT)
            args = await write_args(kernel, tenant, ScopeLevel.TENANT)
            context = MCPRequestContext(scope, can_erase=True)
            with pytest.raises(MCPToolError, match="shared block"):
                await tools.call_tool("memory_block_write", args, context)
            with pytest.raises(MCPToolError):
                await tools.call_tool("memory_block_write", dict(args, shared_block_levels=["tenant"]), context)
            user_grant = replace(context, shared_block_levels=frozenset({ScopeLevel.USER}))
            with pytest.raises(MCPToolError, match="shared block"):
                await tools.call_tool("memory_block_write", args, user_grant)
            grant = replace(context, shared_block_levels=frozenset({ScopeLevel.TENANT}))
            result = await tools.call_tool("memory_block_write", args, grant)
            assert result["block"]["scope"]["session_id"] is None
            assert result["block"]["scope"]["user_id"] is None
            with pytest.raises(MCPToolError, match="shared block"):
                await tools.call_tool("memory_block_write", dict(
                    args, block_id=result["block"]["id"], expected_version=1,
                ), context)

    asyncio.run(run())


def test_bulk_archive_requires_an_explicit_host_capability(store):
    async def run():
        async with store() as (engine, kernel, scope, _):
            tools = tools_for(engine)
            await kernel.ingest_event(MemoryEvent(scope, "user.message", "blue"))
            ctx = MCPRequestContext(scope)
            with pytest.raises(MCPToolError, match="authorized"):
                await tools.call_tool("memory_forget", {"all_in_scope": True}, ctx)
            granted = replace(ctx, can_archive_all=True)
            with pytest.raises(MCPToolError, match="legal erase"):
                await tools.call_tool("memory_forget", {"all_in_scope": True, "mode": "erase"}, granted)
            result = await tools.call_tool("memory_forget", {"all_in_scope": True}, granted)
            assert result["affected_events"] == 1

    asyncio.run(run())


@pytest.mark.parametrize("name,args,field", [
    ("memory_retrieve", dict(text="blue", token_budget=65537), "token_budget"),
    ("memory_ingest", dict(event_type="note", content="x" * 32001), "content"),
    ("memory_ingest", dict(event_type="note", content="blue", metadata={"a": "中" * 22000}), "metadata"),
    ("memory_forget", dict(memory_ids=["x"] * 257), "memory_ids"),
    ("memory_block_write", dict(title="x", content="y", event_ids=["x"] * 257), "event_ids"),
])
def test_over_limit_requests_rejected_before_provider(name, args, field):
    class Provider:
        def manifest(self):
            from types import SimpleNamespace
            return SimpleNamespace(capabilities=MemoryCapabilities(memory_blocks=True))

    with pytest.raises(MCPToolError) as rejection:
        MCPMemoryTools(Provider()).validate_tool_arguments(name, args)
    assert rejection.value.field == field
