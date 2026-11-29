"""Serve old backups only after checking the independently maintained deletion pins."""

import asyncio
import io
from dataclasses import replace

import pytest
import test_atom_admission as admission_tests
from test_atom_admission import POLICY, SELF, source
from test_purge_restore import backup_copy, erase, restorer
from test_registered_fact_lookup import configured

from agent_memory.consolidation.atom_extraction import AtomExtractionPipeline
from agent_memory.consolidation.extraction_rules import RuleBasedAtomAdapter
from agent_memory.domain import ForgetMode, ForgetRequest, MemoryCapabilities, MemoryQuery
from agent_memory.mcp import MCPMemoryTools, MCPRequestContext, MCPToolError
from agent_memory.operations.memory_host import MemoryHost
from agent_memory.operations.restore_readiness import RestoreReadiness
from agent_memory.operations.retention import RetentionError

store = admission_tests.store


async def export(operator):
    stream = io.BytesIO()
    pin = await operator.export_stream(stream)
    return pin, stream.getvalue()


def test_restored_kernel_and_workers_wait_for_latest_external_pin(store, tmp_path):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            await kernel.ingest_event(source(scope, "discard me", identity="one"))
            await kernel.ingest_event(source(scope, "discard me later", identity="two"))
            async with backup_copy(engine.repository, tmp_path) as (backup, _):
                await erase(kernel, scope, "one")
                pin1, journal1 = await export(restorer(engine.repository, scope, clock))
                live = {scope: pin1}
                gate = RestoreReadiness(lambda: live)
                restored = configured(
                    backup,
                    {},
                    restore_readiness=gate,
                    capabilities=MemoryCapabilities(memory_blocks=True),
                )
                api = MCPMemoryTools(restored)
                context = MCPRequestContext(scope)
                rules = RuleBasedAtomAdapter("alice")

                async def accept(*args):
                    return True

                host = MemoryHost(
                    backup,
                    scope,
                    AtomExtractionPipeline(rules, rules),
                    POLICY,
                    SELF,
                    on_accept=accept,
                    restore_readiness=gate,
                )
                with pytest.raises(RetentionError, match="not_ready"):
                    await restored.initialize()
                with pytest.raises(MCPToolError, match="not_ready"):
                    await api.call_tool("memory_get_state", {}, context)
                for read in (
                    lambda: restored.read_block(scope, "missing"),
                    lambda: restored.search_blocks(scope, "missing"),
                    lambda: restored.feedback_status(scope, "missing", "decision"),
                    lambda: restored.feedback_history(scope, "retrieval"),
                    lambda: restored.admission_status(scope, "missing"),
                    lambda: restored.admission_history(scope, "missing"),
                    lambda: restored.extraction_status(scope, "missing"),
                ):
                    with pytest.raises(RetentionError, match="not_ready"):
                        await read()
                with pytest.raises(RetentionError, match="not_ready"):
                    await host.run_once()
                operator = restorer(backup, scope, clock)
                receipt = await gate.replay(operator, io.BytesIO(journal1), reason="backup drill")
                assert (
                    await gate.replay(operator, io.BytesIO(journal1), reason="backup drill")
                    == receipt
                )
                await restored.initialize()
                assert await restored.retrieve(MemoryQuery(scope, "discard"))
                assert (await host.run_once())["extraction"]["claimed"] == 0
                with pytest.raises(RetentionError, match="scope_not_served"):
                    await restored.get_state(replace(scope, session_id="other"))
                await erase(kernel, scope, "two")
                pin2, journal2 = await export(restorer(engine.repository, scope, clock))
                # An independent revocation during an in-flight operation prevents delivery.
                with pytest.raises(RetentionError, match="pin_changed"):
                    async with gate.access(backup, scope):
                        live[scope] = pin2
                with pytest.raises(RetentionError, match="not_ready"):
                    await host.run_once()
                with pytest.raises(RetentionError, match="checkpoint_mismatch"):
                    await gate.replay(operator, io.BytesIO(journal1), reason="backup drill")
                await gate.replay(operator, io.BytesIO(journal2), reason="backup drill")
                assert not (await restored.retrieve(MemoryQuery(scope, "discard"))).citations
                assert (await host.run_once())["extraction"]["claimed"] == 0

    asyncio.run(run())


def test_verified_history_is_reused_only_for_the_same_local_journal_revision(
    store, tmp_path, monkeypatch
):
    async def run():
        async with store() as (engine, writer, scope, clock):
            async with backup_copy(engine.repository, tmp_path) as (backup, _):
                await writer.forget(
                    ForgetRequest(
                        scope,
                        memory_ids=tuple(f"retired-{n}" for n in range(260)),
                        mode=ForgetMode.ERASE,
                    )
                )
                pin, journal = await export(restorer(engine.repository, scope, clock))
                gate = RestoreReadiness(lambda: {scope: pin})
                await gate.replay(
                    restorer(backup, scope, clock), io.BytesIO(journal), reason="drill"
                )
                uow_type = type(backup.unit_of_work())
                original = uow_type.purge_page
                rows = []

                async def counted(self, *args):
                    page = await original(self, *args)
                    rows.append(len(page))
                    return page

                monkeypatch.setattr(uow_type, "purge_page", counted)
                kernel = configured(
                    backup,
                    {},
                    restore_readiness=gate,
                    capabilities=MemoryCapabilities(memory_blocks=True),
                )
                await kernel.read_block(scope, "missing")
                assert sum(rows) == 260
                rows.clear()
                await kernel.search_blocks(scope, "missing")
                await MCPMemoryTools(kernel).call_tool(
                    "memory_get_state", {}, MCPRequestContext(scope)
                )
                assert not rows
                async with backup.unit_of_work() as uow:
                    if hasattr(backup, "pool"):
                        await uow.connection.execute(
                            "UPDATE agent_memory_retention_purges SET mode=mode WHERE cursor=1"
                        )
                    else:
                        await uow.run_sync(
                            lambda conn: conn.execute(
                                "UPDATE retention_purges SET mode=mode WHERE cursor=1"
                            ).close()
                        )
                # Same cursor, epoch and external pin; a local write needs a new full check.
                await gate.verify(backup, scope)
                assert sum(rows) == 260
                rows.clear()
                checks = []
                verify = gate.verify

                async def observed(*args):
                    checks.append(asyncio.current_task())
                    return await verify(*args)

                monkeypatch.setattr(gate, "verify", observed)
                await MCPMemoryTools(kernel).call_tool(
                    "memory_get_state", {}, MCPRequestContext(scope)
                )
                assert checks == [asyncio.current_task()]
                checks.clear()
                async with gate.access(backup, scope):
                    await kernel.read_block(scope, "missing")
                    await asyncio.create_task(kernel.read_block(scope, "missing"))
                assert len(set(checks)) == 2 and len(checks) == 3 and not rows

    asyncio.run(run())


def test_pin_changes_while_verified_journal_replays(store, tmp_path, monkeypatch):
    async def run():
        async with store() as (engine, kernel, scope, clock):
            async with backup_copy(engine.repository, tmp_path) as (backup, _):
                upstream = restorer(engine.repository, scope, clock)
                old, journal = await export(upstream)
                live = {scope: old}
                gate = RestoreReadiness(lambda: live)
                operator = restorer(backup, scope, clock)
                original = operator._replay_verified_stream

                async def interleave(*args):
                    await erase(kernel, scope, "late")
                    live[scope], _ = await export(upstream)
                    return await original(*args)

                monkeypatch.setattr(operator, "_replay_verified_stream", interleave)
                with pytest.raises(RetentionError, match="pin_changed"):
                    await gate.replay(operator, io.BytesIO(journal), reason="first")
                with pytest.raises(RetentionError, match="not_ready"):
                    await gate.verify(backup, scope)

    asyncio.run(run())


def test_atom_review_rechecks_the_pin_after_generation(store, tmp_path):
    async def run():
        async with store() as (engine, writer, scope, clock):
            async with backup_copy(engine.repository, tmp_path) as (backup, _):
                upstream = restorer(engine.repository, scope, clock)
                pin, journal = await export(upstream)
                live = {scope: pin}
                gate = RestoreReadiness(lambda: live)
                await gate.replay(
                    restorer(backup, scope, clock), io.BytesIO(journal), reason="drill"
                )
                kernel = configured(backup, {}, restore_readiness=gate)
                calls = []

                class Adapter(RuleBasedAtomAdapter):
                    async def generate_atoms(self, event):
                        result = await super().generate_atoms(event)
                        assert result
                        await erase(writer, scope, "next")
                        live[scope], _ = await export(upstream)
                        calls.append("generator")
                        return result

                    async def review_atoms(self, event, candidates):
                        calls.append("reviewer")
                        return await super().review_atoms(event, candidates)

                adapter = Adapter("alice")
                with pytest.raises(RetentionError, match="pin_changed"):
                    await kernel.extract_event(
                        source(scope, "我住在杭州。"),
                        pipeline=AtomExtractionPipeline(adapter, adapter),
                        authority=SELF,
                        policy=POLICY,
                    )
                assert calls == ["generator"]

    asyncio.run(run())
