"""Reviewed joins over the ontology registry, store and native SQLite memory."""
import asyncio

import pytest

from agent_memory import AgentMemory, MemoryScope, SQLiteOntologyRegistry
from agent_memory.domain import MemoryQuery
from agent_memory.ontology.store import SQLiteOntologyStore
from agent_memory.retrieval.evidence_research import EvidenceResearchLoop, ResearchLimits
from agent_memory.retrieval.requirement_graph import EvidenceRequirementGraph
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.identity_join import (
    EntityEventRequest, HostIdentityReview, ReviewedDayJoinReader,
    compile_reviewed_day_join, read_identity_snapshot,
)
from agent_memory.retrieval.temporal_join import DateWitness
from test_entity_candidates import projection, SCHEMA


class Approval:
    async def authorize(self, request):
        return True  # Trusted test host, not a model decision.


@pytest.mark.parametrize('mutation', ['none','alias-withdrawal','source-erasure'])
@pytest.mark.parametrize('reader_model_calls', [0, 1])
def test_reviewed_identity_join_with_real_native_store_and_registry(tmp_path, mutation, reader_model_calls):
    async def run():
        scope=MemoryScope('v8-reviewed-join',user_id='alice',session_id='one')
        catalog=SQLiteOntologyRegistry(tmp_path/'registry.db')
        store=SQLiteOntologyStore(tmp_path/'ontology.db')
        await catalog.initialize()
        await catalog.register(scope,SCHEMA)
        await store.initialize()
        await store.register_schema(SCHEMA)
        await catalog.activate(scope,SCHEMA.ontology_id,SCHEMA.version,
                               expected_generation=0,reason='test host prepared index',authorizer=Approval())
        async with AgentMemory.local(tmp_path/'memory.db',scope=scope) as memory:
            first=await memory.remember('Cobalt rehearsal occurred on 2024-02-28.')
            second=await memory.remember('Amber launch occurred on 2024-03-01.')
            other=await memory.remember('A different Alex works in sales.')
            await store.upsert_projection(projection(scope,identity='person:a',label='Alex',
                                                      aliases=('alex-lab',),source=first.event_id))
            await store.upsert_projection(projection(scope,identity='person:b',label='Alex',
                                                      aliases=('alex-sales',),source=other.event_id))
            query=MemoryQuery(scope,'Calendar days between cobalt rehearsal and amber launch',
                              include_current_state=False,token_budget=2048,limit=8)
            reqs=(EntityEventRequest(('Alex','alex-lab'),'rehearsal','cobalt rehearsal'),
                  EntityEventRequest(('person:a',),'launch','amber launch'))
            snap=await read_identity_snapshot(query,reqs,actor='host',ontology_id=SCHEMA.ontology_id,
                                               catalog=catalog,store=store)
            assert dict(snap.candidates)['Alex'].entity_ids==('person:a','person:b')
            assert snap.endpoint(0)==('candidate',('person:a',))
            reviewed=compile_reviewed_day_join(snap,HostIdentityReview(snap.fingerprint,
                                              ('person:a','person:a'),'fixture-host-review'),
                                              limits=ResearchLimits(max_model_calls=0 if reader_model_calls == 0 else 8))
            # Authored event-date semantics independently known by this test host.
            def witnesses(plan,records):
                out=[]
                for idx,source,day in ((0,first.event_id,'2024-02-28'),(1,second.event_id,'2024-03-01')):
                    for r in records:
                        if r.source_id==source and day in r.text:
                            out.append(DateWitness.bind(plan,plan.operands[idx][0],r,
                                                        offset=r.text.index(day),day=day))
                return tuple(out)
            typed=ReviewedDayJoinReader(reviewed,witnesses,catalog=catalog,store=store)
            reader_allowances=[]
            async def reader(c,records,allowance):
                reader_allowances.append(allowance.max_model_calls)
                assert allowance.max_model_calls == reader_model_calls
                assessment=await typed(c,records,allowance)
                if len(assessment.supports)==3:
                    if mutation=='alias-withdrawal':
                        await store.invalidate_sources(scope,(first.event_id,))
                    elif mutation=='source-erasure':
                        await memory.forget(memory_ids=(second.event_id,),erase=True)
                return assessment
            plan=reviewed.plan
            graph=EvidenceRequirementGraph.for_contract(plan.contract, (
                (plan.relation_id, tuple(rid for rid, _ in plan.operands)),
            )) if reader_model_calls == 0 else None
            result=await EvidenceResearchLoop(SQLiteResearchBackend.from_memory(memory),reader,
                      temporal_resolver=typed.resolve, reader_model_calls=reader_model_calls,
                      requirement_graph=graph).answer(plan.contract)
            assert result.model_calls==0 and not result.entailment_verified
            assert reader_allowances
            assert result.model_call_reservations == sum(reader_allowances)
            if mutation=='none':
                assert result.status=='answered'
                assert '2 calendar days (2024-02-28 to 2024-03-01)' in result.answer
                assert {first.event_id,second.event_id}<={r.source_id for r in result.evidence}
            else:
                assert result.status=='partial' and result.answer is None and result.evidence==()
                assert result.reason==('callback_failed' if mutation=='alias-withdrawal'
                                       else 'evidence_changed_before_delivery')
    asyncio.run(run())
