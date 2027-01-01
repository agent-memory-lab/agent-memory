"""Transport contracts for typed, exact-partition block operations."""

import asyncio
from dataclasses import replace

import pytest

from agent_memory import (
    DeletionAuditService, ForgetRequest, MCPMemoryTools, MCPRequestContext, MCPToolError,
    MemoryEvent, MemoryScope, SQLiteDeletionAuditSink,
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


@pytest.mark.parametrize("block", [False, True])
def test_audit_executes_the_target_signed_before_the_first_await(store, tmp_path, block):
    async def run():
        async with store() as (engine, kernel, scope, _):
            provider = configured(engine.repository, {}, capabilities=MemoryCapabilities(memory_blocks=True))
            tools = MCPMemoryTools(provider)
            ctx = MCPRequestContext(scope)
            args = await write_args(kernel, scope, ScopeLevel.SESSION)
            ids = [(await tools.call_tool("memory_block_write", args, ctx))["block"]["id"]
                   for _ in range(2)]
            caller_ids = [ids[0]]

            class Sink(SQLiteDeletionAuditSink):
                async def record(self, receipt):
                    await super().record(receipt)
                    if receipt.status == "pending":
                        caller_ids[0] = ids[1]

            service = DeletionAuditService(Sink(tmp_path / "audit.db"), secret=b"test" * 10)
            receipt = await service.forget(
                provider, ForgetRequest(scope, caller_ids), actor="host", block=block,
            )
            assert caller_ids == [ids[1]]
            assert service.verify(receipt) and receipt.affected_artifacts == 1
            assert await provider.read_block(scope, ids[0]) is None
            assert await provider.read_block(scope, ids[1]) is not None

    asyncio.run(run())


def test_invalid_audit_selectors_are_rejected_before_admission():
    class NoWrites:
        async def record(self, receipt):
            pytest.fail("invalid selector reached the audit log")

    service = DeletionAuditService(NoWrites(), secret=b"test" * 10)
    scope = MemoryScope("synthetic")
    for targets, block in (([" "], True), ("A", True), (["A"], "false"), (["A", "B"], True)):
        with pytest.raises(ValueError):
            asyncio.run(service.forget(None, ForgetRequest(scope, targets), actor="host", block=block))


def test_explicit_block_id_must_allow_later_read_and_deletion(store):
    async def run():
        async with store() as (engine, kernel, scope, _):
            tools = tools_for(engine)
            ctx = MCPRequestContext(scope)
            args = await write_args(kernel, scope, ScopeLevel.SESSION)
            for invalid in ("", "  "):
                with pytest.raises(MCPToolError) as error:
                    await tools.call_tool("memory_block_write", dict(args, block_id=invalid), ctx)
                assert error.value.field == "block_id"
            saved = await tools.call_tool("memory_block_write", dict(args, block_id=None), ctx)
            selector = {"block_id": saved["block"]["id"]}
            assert (await tools.call_tool("memory_block_forget", selector, ctx))["outcome"] == "applied"

    asyncio.run(run())


def test_embedded_ingest_discards_legacy_tenant_hint_before_validation(store):
    async def run():
        async with store() as (engine, kernel, scope, _):
            tools = MCPMemoryTools(kernel)
            ctx = MCPRequestContext(scope, actor="trusted-host")
            other = replace(scope, tenant_id="other-tenant")
            args = dict(event_type="user.message", content="Scoped note.",
                        tenant_id=other.tenant_id, idempotency_key="legacy-tenant-hint")
            # The published transport contract still excludes scope hints.
            with pytest.raises(MCPToolError, match="unknown tool argument"):
                tools.validate_tool_arguments("memory_ingest", args)
            result = await tools.call_tool("memory_ingest", args, ctx)
            assert args["tenant_id"] == other.tenant_id
            again = await tools.call_tool("memory_ingest", dict(args, tenant_id="third"), ctx)
            assert again["duplicate"] and again["event_id"] == result["event_id"]
            async with engine.repository.unit_of_work() as uow:
                event = await uow.get_source_event(scope, result["event_id"])
                assert event.scope == scope and event.actor == ctx.actor
                assert "tenant_id" not in event.metadata
                assert await uow.get_source_event(other, result["event_id"]) is None
            for extra in (dict(scope={}), dict(can_erase=True), dict(actor="other"),
                          dict(content="x" * 32_001), dict(metadata={"k": "x" * 64_000})):
                with pytest.raises(MCPToolError):
                    await tools.call_tool("memory_ingest", {**args, **extra}, ctx)
            with pytest.raises(MCPToolError):
                await tools.call_tool("memory_forget", dict(tenant_id="other", all_in_scope=True), ctx)

    asyncio.run(run())
