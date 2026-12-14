"""Native SQLite integration acceptance, prepared but NOT executed in the sandbox.

Copy into tests/ after applying the research patch on the pinned full checkout.
"""
import asyncio
from dataclasses import replace

import pytest

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_research import (
    EvidenceGap, EvidenceRequirement, EvidenceResearchLoop, EvidenceUse,
    QueryContract, ReaderAssessment, ResearchLimits,
)
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.packing import token_estimate


@pytest.mark.parametrize('erase_after_second_read', [False, True])
def test_budgeted_wave_real_native_and_final_guard(tmp_path, erase_after_second_read):
    async def run():
        scope = MemoryScope('v8-budgeted-wave', session_id='one')
        async with AgentMemory.local(tmp_path / 'native.db', scope=scope) as memory:
            await memory.remember('Deployment briefing references violet.')
            second = await memory.remember('Violet specialist is Mei.')
            contract = QueryContract(
                MemoryQuery(scope, 'deployment', limit=4, token_budget=256,
                            include_current_state=False),
                (EvidenceRequirement('briefing', 'deployment briefing'),
                 EvidenceRequirement('owner', 'violet specialist')),
                limits=ResearchLimits(max_evidence_items=4),
            )
            backend = SQLiteResearchBackend.from_memory(memory)
            search = backend.search
            finalize = backend.finalize
            searches, guards, readers = [], [], []

            async def observe_search(c, requirement, route, allowance):
                searches.append((c.query.token_budget, c.query.limit, c.fingerprint))
                return await search(c, requirement, route, allowance)

            async def observe_finalize(c, bundles, receipts, allowance):
                guards.append(c.fingerprint)
                return await finalize(c, bundles, receipts, allowance)

            backend.search = observe_search
            backend.finalize = observe_finalize

            async def reader(c, records, allowance):
                readers.append(c.fingerprint)
                supports, gaps = [], []
                for name, text in [('briefing','Deployment briefing'),('owner','Mei')]:
                    keys = tuple(r.key for r in records if text in r.text)
                    if keys:
                        supports.append(EvidenceUse(name, keys))
                    else:
                        gaps.append(EvidenceGap(name))
                if erase_after_second_read and not gaps:
                    await memory.forget(memory_ids=(second.event_id,), erase=True)
                return ReaderAssessment('Mei.' if not gaps else '', tuple(supports), tuple(gaps))

            result = await EvidenceResearchLoop(
                backend, reader, reserve_research_budget=True,
            ).answer(contract)
            assert searches[0][:2] == (128, 2)
            assert len(searches) == 2, 'native fixture must exercise the second wave'
            assert all(fp == contract.fingerprint for fp in guards + readers)
            assert result.model_calls == 0
            if erase_after_second_read:
                assert result.status == 'partial'
                assert result.reason == 'evidence_changed_before_delivery'
                assert result.answer is None and result.evidence == ()
            else:
                assert result.status == 'answered' and result.answer == 'Mei.'
                assert len(result.evidence) <= 4
                assert sum(token_estimate(r.text) for r in result.evidence) <= 256
                assert result.entailment_verified is False
    asyncio.run(run())
