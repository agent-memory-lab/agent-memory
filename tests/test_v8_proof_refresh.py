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
