"""Verify all reader dependencies against native SQLite before returning a proof."""
import asyncio

import pytest

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_research import EvidenceResearchLoop
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.evidence_research_contracts import (
    QueryContract, EvidenceRequirement, ResearchLimits, EvidenceUse, ReaderAssessment,
    TemporalResolution, digest,
)
from agent_memory.retrieval.requirement_graph import EvidenceRequirementGraph
from agent_memory.retrieval.evidence_proof import ProvenResearchResult, validate_proven_result


@pytest.mark.parametrize('erase',['none','uncited','support'])
def test_proof_checks_all_actual_native_reader_inputs(tmp_path, erase):
    async def run():
        scope=MemoryScope('v8-proof-integration',session_id='one')
        async with AgentMemory.local(tmp_path/'memory.db',scope=scope) as memory:
            a=await memory.remember('Cobalt rehearsal and Amber launch timeline: rehearsal on 2024-02-28.')
            b=await memory.remember('Cobalt rehearsal and Amber launch timeline: launch on 2024-03-01.')
            x=await memory.remember('Cobalt rehearsal and Amber launch timeline: background logistics notes.')
            query=MemoryQuery(scope,'Cobalt rehearsal and Amber launch timeline',
                              limit=10,token_budget=2048,include_current_state=False)
            c=QueryContract(query,(EvidenceRequirement('a','cobalt rehearsal'),
                    EvidenceRequirement('b','amber launch'),
                    EvidenceRequirement('join','calendar days elapsed',kind='temporal',precision='day')),
                    limits=ResearchLimits(max_model_calls=0,max_evidence_items=10))
            graph=EvidenceRequirementGraph.for_contract(c,(('join',('a','b')),))
            observed=[]
            async def reader(contract,records,allowance):
                assert allowance.max_model_calls==0
                seen={r.source_id:r.key for r in records}
                # The fixture must genuinely send the uncited record to the reader.
                assert {a.event_id,b.event_id,x.event_id} <= set(seen)
                observed.append(set(seen))
                ak,bk=seen[a.event_id],seen[b.event_id]
                return ReaderAssessment('',(EvidenceUse('a',(ak,)),EvidenceUse('b',(bk,)),
                                             EvidenceUse('join',(ak,bk))))
            async def resolver(contract,records,allowance):
                # Independently authored fixture dates; no model or inferred identity.
                seen={r.source_id:r.key for r in records}
                if erase!='none':
                    await memory.forget(memory_ids=((x if erase=='uncited' else a).event_id,),erase=True)
                return (TemporalResolution('join','2 calendar days','day',False,
                                           (seen[a.event_id],seen[b.event_id])),)
            backend=SQLiteResearchBackend.from_memory(memory)
            result=await EvidenceResearchLoop(backend,reader,temporal_resolver=resolver,
                    reader_model_calls=0,requirement_graph=graph,
                    proof_context_sha256=digest('native-fixture-reviewed-policy/1')).answer(c)
            assert observed
            assert result.model_calls==result.model_call_reservations==0
            if erase=='none':
                assert type(result) is ProvenResearchResult and result.status=='answered'
                validate_proven_result(result)
                key=next(r.key for r in result.evidence if r.source_id==x.event_id)
                assert key in dict(result.proof.content.processing_refs)
                assert all(key not in n.evidence_keys for n in result.proof.content.nodes)
            else:
                assert result.status=='partial' and result.answer is None and not result.evidence
                assert not hasattr(result,'proof')
                assert result.reason==('processing_evidence_changed_before_delivery' if erase=='uncited'
                                       else 'evidence_changed_before_delivery')
    asyncio.run(run())
