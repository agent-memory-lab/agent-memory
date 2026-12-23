"""Native source changes, open-range insertions and bounded proof refresh."""
import asyncio
from dataclasses import replace

import pytest

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_proof import validate_proven_result
from agent_memory.retrieval.evidence_research import EvidenceResearchLoop
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.evidence_research_contracts import (
    EvidenceRequirement, EvidenceUse, QueryContract, ReaderAssessment,
    ResearchLimits, TemporalResolution, digest,
)
from agent_memory.retrieval.proof_refresh import OpenProofRefresh
from agent_memory.retrieval.sqlite_proof_refresh import SQLiteProofWatch
from agent_memory.retrieval.requirement_graph import EvidenceRequirementGraph


def _fixture(memory, scope, *, rounds=2, after_read=None):
    contract = QueryContract(
        MemoryQuery(scope, "Cobalt rehearsal", limit=8, token_budget=512,
                    include_current_state=False),
        (EvidenceRequirement("event", "Cobalt rehearsal"),
         EvidenceRequirement("date", "day", kind="temporal", precision="day")),
        limits=ResearchLimits(max_rounds=rounds, max_calls=5, max_model_calls=0),
    )
    graph = EvidenceRequirementGraph.for_contract(contract, (("date", ("event",)),))
    seen = []

    async def reader(c, records, allowance):
        seen.append(tuple(r.source_id for r in records))
        if len(records) != 1:
            return ReaderAssessment()
        keys = (records[0].key,)
        return ReaderAssessment("", (EvidenceUse("event", keys), EvidenceUse("date", keys)))

    async def resolver(c, records, allowance):
        if after_read:
            await after_read()
        row = records[0]
        return (TemporalResolution("date", row.text.split()[-1], "day", False, (row.key,)),)

    loop = EvidenceResearchLoop(
        SQLiteResearchBackend.from_memory(memory), reader, reader_model_calls=0,
        temporal_resolver=resolver, requirement_graph=graph, proof_context_sha256=digest("host/1"),
    )
    return loop, contract, seen


def test_erase_replace_and_empty_refresh_do_not_reuse_proof(tmp_path):
    async def run():
        scope = MemoryScope("proof-refresh", session_id="one")
        async with AgentMemory.local(tmp_path / "native.db", scope=scope) as memory:
            old = await memory.remember("Cobalt rehearsal 2026-02-15")
            loop, contract, seen = _fixture(memory, scope)
            refresh = OpenProofRefresh(contract)
            first = await refresh.refresh(loop, contract)
            validate_proven_result(first)
            assert first.answer.endswith("2026-02-15")
            again = await refresh.refresh(loop, contract)
            assert again.proof.validation.attempt_id != first.proof.validation.attempt_id
            assert refresh.revisions == (1, 2)
            assert seen == [(old.event_id,)] * 2

            refresh.invalidate()
            await memory.forget(memory_ids=(old.event_id,), erase=True)
            empty = await refresh.refresh(loop, contract)
            assert empty.status == "partial" and empty.answer is None and not empty.evidence
            assert not hasattr(empty, "proof") and refresh.revisions == (1, 2)
            assert empty.calls <= contract.limits.max_calls
            assert not seen[-1]

            refresh.invalidate()
            new = await memory.remember("Cobalt rehearsal 2026-03-12")
            changed = await refresh.refresh(loop, contract)
            validate_proven_result(changed)
            assert changed.answer.endswith("2026-03-12")
            assert refresh.revisions == (2, 3)
            assert seen[-1] == (new.event_id,)
            assert changed.calls == 5 and changed.model_calls == 0
            assert not set(dict(first.proof.content.processing_refs)).intersection(
                dict(changed.proof.content.processing_refs)
            )
            with pytest.raises(ValueError, match="bound_proof_refresh"):
                await refresh.refresh(loop, replace(contract, query=replace(
                    contract.query, text="other question"
                )))
    asyncio.run(run())


@pytest.mark.parametrize("fenced", [False, True])
def test_insert_after_read_keeps_old_rows_valid_but_changes_the_range(tmp_path, fenced):
    async def run():
        scope = MemoryScope("proof-insert", session_id="one")
        async with AgentMemory.local(tmp_path / "native.db", scope=scope) as memory:
            await memory.remember("Cobalt rehearsal 2026-02-15")

            async def insert():
                await memory.remember("Cobalt rehearsal 2026-03-12")
                refresh.invalidate()
                if fenced:
                    with pytest.raises(RuntimeError, match="in_progress"):
                        await refresh.refresh(loop, contract)

            loop, contract, seen = _fixture(memory, scope, after_read=insert)
            refresh = OpenProofRefresh(contract)
            if not fenced:
                # The row guard verifies old dependencies, not range completeness.
                observation = await loop.answer(contract)
                assert observation.answer.endswith("2026-02-15")
                return
            late = await refresh.refresh(loop, contract)
            assert late.status == "partial" and late.reason == "refresh_invalidated"
            assert late.calls == 4 and late.reserved_tokens > 0 and len(seen) == 1
            assert not late.evidence and not late.events and late.answer is None
            assert not hasattr(late, "proof") and refresh.revisions == (0, 0)
            # Later explicit refresh must see both conflicting rows and abstain.
            conflict = await refresh.refresh(loop, contract)
            assert len(seen[-1]) == 2 and conflict.answer is None
            assert conflict.status == "partial" and refresh.revisions == (0, 0)
    asyncio.run(run())


def test_invalidation_during_retrieval_prevents_new_reader_calls(tmp_path):
    async def run():
        scope = MemoryScope("proof-window", session_id="one")
        async with AgentMemory.local(tmp_path / "native.db", scope=scope) as memory:
            await memory.remember("Cobalt rehearsal 2026-02-15")
            loop, contract, seen = _fixture(memory, scope)
            refresh = OpenProofRefresh(contract)
            search = loop.backend.search

            async def changed(*args):
                batch = await search(*args)
                refresh.invalidate()
                return batch

            loop.backend.search = changed
            rejected = await refresh.refresh(loop, contract)
            assert rejected.reason == "refresh_invalidated" and rejected.calls == 1
            assert not seen and not rejected.evidence and not rejected.events
            loop.backend.search = search
            valid = await refresh.refresh(loop, contract)
            validate_proven_result(valid)
            assert refresh.revisions == (1, 1) and len(seen) == 1
    asyncio.run(run())


def test_native_watch_empty_insert_delete_and_refresh_without_manual_notification(tmp_path):
    async def run():
        scope = MemoryScope("auto-proof", session_id="one")
        async with AgentMemory.local(tmp_path / "native.db", scope=scope) as memory:
            loop, contract, seen = _fixture(memory, scope)
            watch = await SQLiteProofWatch.open(loop, contract)
            empty = await watch.next_change()
            assert empty.status == "partial" and not empty.answer
            assert await watch.next_change() is None
            # Commit after polling starts, with no host call to invalidate.
            pending = asyncio.create_task(watch.next_change(polls=20))
            await asyncio.sleep(0)
            old = await memory.remember("Cobalt rehearsal 2026-02-15")
            first = await pending
            validate_proven_result(first)
            assert first.answer.endswith("2026-02-15") and first.calls == 5
            before = len(seen)
            # Native retrieval itself writes evolution_records to this database.
            assert await watch.next_change(polls=2) is None and len(seen) == before
            await memory.forget(memory_ids=(old.event_id,), erase=True)
            erased = await watch.next_change()
            assert erased.status == "partial" and not erased.answer and not erased.evidence
            await memory.remember("Cobalt rehearsal 2026-03-12")
            current = await watch.next_change()
            validate_proven_result(current)
            assert current.answer.endswith("2026-03-12")
            assert current.calls <= contract.limits.max_calls and current.model_calls == 0
            assert await watch.next_change() is None
            with pytest.raises(ValueError, match="poll_budget"):
                await watch.next_change(polls=21)
    asyncio.run(run())


@pytest.mark.parametrize("boundary", ["search", "final", "missing_trigger"])
def test_native_watch_fences_concurrent_commits_even_during_last_guard(tmp_path, boundary):
    async def run():
        scope = MemoryScope("proof-race", session_id="one")
        async with AgentMemory.local(tmp_path / "native.db", scope=scope) as memory:
            await memory.remember("Cobalt rehearsal 2026-02-15")
            loop, contract, seen = _fixture(memory, scope)
            watch = await SQLiteProofWatch.open(loop, contract)
            backend = loop.backend
            search, guard = backend.search, backend.finalize
            checks = []

            async def observe_search(*args):
                result = await search(*args)
                if boundary == "search":
                    await memory.remember("Cobalt rehearsal 2026-03-12")
                return result

            async def observe_guard(*args):
                result = await guard(*args)
                checks.append(1)
                if len(checks) == 2:
                    if boundary == "missing_trigger":
                        with backend.repository._connection() as db:
                            db.execute("DROP TRIGGER open_proof_watch_events_INSERT")
                    else:
                        await memory.remember("Cobalt rehearsal 2026-03-12")
                return result

            backend.search, backend.finalize = observe_search, observe_guard
            stale = await watch.next_change(polls=20)
            assert stale.reason == "refresh_invalidated" and stale.answer is None
            assert not stale.evidence and not stale.events and not hasattr(stale, "proof")
            assert stale.calls == (1 if boundary == "search" else 5)
            assert len(seen) == (0 if boundary == "search" else 1)
            backend.search, backend.finalize = search, guard
            if boundary == "missing_trigger":
                with pytest.raises(ValueError, match="trigger_unavailable"):
                    await watch.next_change()
                return
            conflict = await watch.next_change()
            assert len(seen[-1]) == 2 and conflict.status == "partial" and not conflict.answer
            assert await watch.next_change() is None
    asyncio.run(run())


def test_native_watch_ignores_rollback_and_preserves_cancelled_work(tmp_path):
    async def run():
        scope = MemoryScope("proof-rollback", session_id="one")
        async with AgentMemory.local(tmp_path / "native.db", scope=scope) as memory:
            row = await memory.remember("Cobalt rehearsal 2026-02-15")
            loop, contract, seen = _fixture(memory, scope)
            watch = await SQLiteProofWatch.open(loop, contract)
            validate_proven_result(await watch.next_change())
            repository = loop.backend.repository
            update = "UPDATE events SET content=content WHERE id=?"
            with repository._connection() as db:
                assert db.execute(update, (row.event_id,)).rowcount == 1
                db.rollback()
            assert await watch.next_change() is None
            with repository._connection() as db:
                assert db.execute(update, (row.event_id,)).rowcount == 1

            async def cancelled(*args):
                raise asyncio.CancelledError

            search = loop.backend.search
            loop.backend.search = cancelled
            with pytest.raises(asyncio.CancelledError):
                await watch.next_change()
            loop.backend.search = search
            validate_proven_result(await watch.next_change())
            assert len(seen) == 2
            assert await watch.next_change() is None
    asyncio.run(run())


def test_native_append_filters_only_invisible_partitions(tmp_path):
    async def run():
        scope = MemoryScope("proof-filter", user_id="alice", agent_id="bot",
                            workspace_id="office", session_id="one")
        path = tmp_path / "native.db"
        async with AgentMemory.local(path, scope=scope) as memory:
            await memory.remember("Cobalt rehearsal 2026-02-15")
            loop, contract, seen = _fixture(memory, scope)
            watch = await SQLiteProofWatch.open(loop, contract)
            validate_proven_result(await watch.next_change())
            for other in (replace(scope, tenant_id="elsewhere"), replace(scope, namespace="other"),
                          replace(scope, session_id="two"), replace(scope, user_id="bob")):
                async with AgentMemory.local(path, scope=other) as outside:
                    await outside.remember("Cobalt rehearsal 2026-03-12")
                assert await watch.next_change() is None
            assert len(seen) == 1
            shared = replace(scope, user_id=None, workspace_id=None)
            async with AgentMemory.local(path, scope=shared) as parent:
                row = await parent.remember("Cobalt rehearsal 2026-04-14")
            conflict = await watch.next_change()
            assert conflict.status == "partial" and row.event_id in seen[-1]
            assert await watch.next_change() is None
            # A move or removal must invalidate both sides, including the old owner.
            with loop.backend.repository._connection() as db:
                db.execute("DELETE FROM events WHERE id=?", (row.event_id,))
            validate_proven_result(await watch.next_change())
    asyncio.run(run())


@pytest.mark.parametrize("change", ["replacement", "missing_key", "lost_range"])
def test_append_fallback_or_unavailable_range_never_skips_refresh(tmp_path, change):
    async def run():
        scope = MemoryScope("proof-fallback", session_id="one")
        async with AgentMemory.local(tmp_path / "native.db", scope=scope) as memory:
            row = await memory.remember("Cobalt rehearsal 2026-02-15")
            loop, contract, seen = _fixture(memory, scope)
            watch = await SQLiteProofWatch.open(loop, contract)
            validate_proven_result(await watch.next_change())
            with loop.backend.repository._connection() as db:
                if change == "lost_range":
                    db.execute("DELETE FROM open_proof_ranges WHERE partition_key=?",
                               (scope.partition_key(),))
                else:
                    # A REPLACE can silently delete a visible row when the new
                    # row has the same id but is outside the watched scope.
                    source = dict(db.execute("SELECT * FROM events WHERE id=?", (row.event_id,)).fetchone())
                    other = replace(scope, session_id="other")
                    source.update(session_id=other.session_id, partition_key=other.partition_key())
                    if change == "missing_key":
                        source.update(id="unbound", partition_key="")
                    marks = ",".join("?" for _ in source)
                    db.execute(f"INSERT OR REPLACE INTO events VALUES({marks})", tuple(source.values()))
            if change == "lost_range":
                with pytest.raises(ValueError, match="range_unavailable"):
                    await watch.next_change()
                return
            updated = await watch.next_change()
            assert updated is not None and len(seen) > 1
            if change == "replacement":
                assert updated.status == "partial" and updated.answer is None
    asyncio.run(run())


def test_native_foreign_mutations_do_not_restart_reader(tmp_path):
    async def run():
        scope = MemoryScope("proof-mutations", session_id="one")
        path = tmp_path / "native.db"
        async with AgentMemory.local(path, scope=scope) as memory:
            await memory.remember("Cobalt rehearsal 2026-02-15")
            loop, contract, seen = _fixture(memory, scope)
            repository = loop.backend.repository
            watch = await SQLiteProofWatch.open(loop, contract)
            validate_proven_result(await watch.next_change())
            async with AgentMemory.local(path, scope=replace(scope, session_id="other")) as foreign:
                outside = await foreign.remember("Cobalt rehearsal 2026-04-14")
            for statement in ("UPDATE events SET content='Cobalt rehearsal 2026-03-13'",
                              "DELETE FROM events"):
                with repository._connection() as db:
                    assert db.execute(statement + " WHERE id=?", (outside.event_id,)).rowcount == 1
                assert await watch.next_change() is None
            assert len(seen) == 1
    asyncio.run(run())


def test_moving_event_refreshes_old_and_new_scopes(tmp_path):
    async def run():
        source = MemoryScope("proof-move", session_id="from")
        target = replace(source, session_id="to")
        path = tmp_path / "native.db"
        async with (AgentMemory.local(path, scope=source) as left,
                    AgentMemory.local(path, scope=target) as right):
            event = await left.remember("Cobalt rehearsal 2026-02-15")
            a, ca, _ = _fixture(left, source)
            b, cb, _ = _fixture(right, target)
            first = await SQLiteProofWatch.open(a, ca)
            second = await SQLiteProofWatch.open(b, cb)
            validate_proven_result(await first.next_change())
            assert (await second.next_change()).status == "partial"
            with a.backend.repository._connection() as db:
                db.execute("UPDATE events SET session_id=?,partition_key=? WHERE id=?",
                           (target.session_id, target.partition_key(), event.event_id))
            assert (await first.next_change()).status == "partial"
            validate_proven_result(await second.next_change())
            assert await first.next_change() is None and await second.next_change() is None
    asyncio.run(run())


@pytest.mark.parametrize("change", ["update", "delete"])
def test_admission_reference_preserves_global_invalidation(tmp_path, change):
    async def run():
        scope = MemoryScope("proof-reference", session_id="one")
        path = tmp_path / "native.db"
        async with AgentMemory.local(path, scope=scope) as memory:
            await memory.remember("Cobalt rehearsal 2026-02-15")
            loop, contract, seen = _fixture(memory, scope)
            async with AgentMemory.local(path, scope=replace(scope, session_id="two")) as other:
                row = await other.remember("Outside event")
            repository = loop.backend.repository
            with repository._connection() as db:
                db.execute(
                    "INSERT INTO admission_records "
                    "(record_id,partition_key,event_id,slot_key,scope_json,payload_json,version,recorded_at) "
                    "VALUES('ref',?,'root','slot','{}',json_object('source_event_id',?),1,'2026-01-01')",
                    (scope.partition_key(), row.event_id),
                )
            watch = await SQLiteProofWatch.open(loop, contract)
            validate_proven_result(await watch.next_change())
            with repository._connection() as db:
                statement = "DELETE FROM events" if change == "delete" else "UPDATE events SET actor='other'"
                db.execute(statement + " WHERE id=?", (row.event_id,))
            validate_proven_result(await watch.next_change())
            assert len(seen) == 2
    asyncio.run(run())
