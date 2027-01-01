"""Host graph, zero-model admission and unchanged evidence guards.

Uses real contract/loop types with deterministic backend ports, never a model.
Native SQLite coverage lives in test_v8_identity_join_integration.py.
"""
import asyncio
import random
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import patch

from agent_memory.domain import MemoryScope, MemoryQuery, MemoryItem, MemoryKind, MemoryBundle, MemoryCapabilities
from agent_memory.retrieval import evidence_research as loop_module
from agent_memory.retrieval.evidence_research import EvidenceResearchLoop
from agent_memory.retrieval.evidence_research_contracts import (
    QueryContract, EvidenceRequirement, EvidenceUse, EvidenceGap, ReaderAssessment,
    ResearchLimits, RetrievalBatch, FinalizedEvidence, TemporalResolution, digest,
)
from agent_memory.retrieval.requirement_graph import EvidenceRequirementGraph
from agent_memory.retrieval.packing import token_estimate
from agent_memory.retrieval.identity_join import compile_reviewed_day_join, ReviewedDayJoinReader
from test_v8_identity_join import Catalog, Store, snapshot, approve, witnesses


def contract(*, model_calls=0, calls=24, rounds=3, tokens=65536, temporal=True, **kwargs):
    q=MemoryQuery(MemoryScope('v8-requirements',session_id='s1'), 'A and B',
                  token_budget=256, limit=4, include_current_state=False, request_id='fixed')
    reqs=(EvidenceRequirement('a','A'),EvidenceRequirement('b','B'))
    if temporal: reqs+= (EvidenceRequirement('join','A and B',kind='temporal',precision='day'),)
    return QueryContract(q,reqs,limits=ResearchLimits(max_model_calls=model_calls,max_calls=calls,
        max_rounds=rounds,max_reserved_tokens=tokens,max_evidence_items=4),**kwargs)


def graph(c):
    return EvidenceRequirementGraph.for_contract(c,(('join',('a','b')),))


def item(name,text=None):
    return MemoryItem(name,MemoryKind.EVENT,text or (name+' '+('x'*254)),1.0,
                      datetime(2026,12,12,tzinfo=UTC),{'source_revision':'v1'})


def bundle(items):
    items=tuple(items)
    return MemoryBundle((),items,(),(),(),sum(token_estimate(i.text) for i in items),{},MemoryCapabilities())


class Backend:
    guard_reader_input=True
    reader_budget=None
    supports_history=False
    semantic_model_calls=0

    def __init__(self,c,initial,followup=None):
        self.bound_scope=c.query.scope
        self.initial=tuple(initial)
        self.followup=followup or {}
        self.searches=[]; self.guards=[];self.revoked=set()

    async def search(self,c,req,route,allowance):
        rid=req.id if req else None
        self.searches.append((rid,route,c.query.token_budget,c.query.limit,allowance.max_model_calls))
        candidates=self.initial if req is None else self.followup.get(rid,())
        selected=[];budget=c.query.token_budget
        for i in candidates:
            if i.id in self.revoked: continue
            cost=token_estimate(i.text)
            if cost>budget:continue
            selected.append(i);budget-=cost
            if len(selected)>=c.query.limit:break
        return RetrievalBatch(bundle(selected))

    async def finalize_reviewed(self, c, bundles, receipts, allowance, *, reviewed, catalog, store):
        from agent_memory.retrieval.identity_join import identity_snapshot_is_current

        if not await identity_snapshot_is_current(reviewed.snapshot, catalog=catalog, store=store):
            return None
        return await self.finalize(c, bundles, receipts, allowance)

    async def finalize(self,c,bundles,receipts,allowance):
        self.guards.append(c.fingerprint)
        return FinalizedEvidence(tuple(bundle(i for i in b.relevant_memories if i.id not in self.revoked)
                                       for b in bundles),receipts)


class GraphTests(unittest.TestCase):
    def test_contract_binding_and_canonical_dependency_order(self):
        c=contract();g=graph(c)
        self.assertEqual(g,EvidenceRequirementGraph.for_contract(c,(('join',('b','a')),)))
        self.assertEqual(len(g.fingerprint),64)
        for other in (replace(c,query=replace(c.query,scope=MemoryScope('foreign'))),
                      replace(c,limits=replace(c.limits,max_calls=25)),
                      replace(c,actor='other')):
            with self.assertRaisesRegex(ValueError,'contract_mismatch'):g.validate_contract(other)

    def test_invalid_edges_cycles_and_unknown_nodes(self):
        c=contract()
        for edges in ((), (('join',()),), (('join',('join',)),),
                      (('join',('a','a')),), (('join',('a',)),('join',('b',))),
                      (('a',('b',)),), (('join',('unknown',)),),
                      (('a',('join',)),('join',('a',))),
                      (('join',('a','b')), ['x',('y',)])):
            with self.subTest(edges=edges),self.assertRaises(ValueError):
                EvidenceRequirementGraph.for_contract(c,edges)

    def test_closed_world_registered_view_and_unbounded_graph_rejected(self):
        c=contract()
        for kind in ('enumeration','absence'):
            other=replace(c,requirements=(*c.requirements,EvidenceRequirement('closed','list',kind,
                                                 ('census',),'registered')))
            with self.assertRaisesRegex(ValueError,'closed_world'):
                graph(other)
        with self.assertRaisesRegex(ValueError,'contract_mismatch'):
            graph(replace(c,registered_question='view'))
        with self.assertRaises(ValueError):
            EvidenceRequirementGraph(c.fingerprint,tuple((str(i),('a',)) for i in range(17)))

    def test_transitive_missing_and_proof_closure(self):
        c=contract();c=replace(c,requirements=(*c.requirements,
            EvidenceRequirement('later','next operation',kind='temporal',precision='day')))
        g=EvidenceRequirementGraph.for_contract(c,(('later',('join',)),('join',('b','a'))))
        s={'a':('a1',),'b':('b1',),'join':('a1','b1'),'later':('a1','b1')}
        t={rid:TemporalResolution(rid,'computed','day',False,('a1','b1')) for rid in ('join','later')}
        self.assertEqual(g.propagate_missing(c,(),s,t),())
        self.assertEqual(g.propagate_missing(c,('a',),s,t),('a','join','later'))
        self.assertEqual(g.propagate_missing(c,(),{**s,'join':('a1',)},t),('join','later'))
        self.assertEqual(g.propagate_missing(c,(),s,{**t,'join':replace(t['join'],evidence_keys=('a1',))}),('join','later'))

    def test_leaf_frontier_host_route_order_and_attempt_deduplication(self):
        c=contract();c=replace(c,requirements=(replace(c.requirements[0],allowed_routes=('native','semantic')),
                                              *c.requirements[1:]))
        g=graph(c)
        self.assertEqual(g.next_gaps(c,('a','b','join'),{('a','native')}),
                         (EvidenceGap('a','semantic'),EvidenceGap('b')))
        self.assertEqual(g.next_gaps(c,('join',),set()),())
        self.assertEqual(g.next_gaps(c,('a','join'),{('a','native'),('a','semantic')}),())

    def test_random_dags_against_independent_fixed_point(self):
        rng=random.Random(42)
        for _ in range(300):
            c=contract(); n=rng.randrange(3,17)
            reqs=tuple(EvidenceRequirement(str(i),f'node-{i}',kind='fact' if i<2 else 'temporal',
                                          precision='unspecified' if i<2 else 'day') for i in range(n))
            c=replace(c,requirements=reqs)
            edges=tuple((str(i),tuple(str(j) for j in rng.sample(range(i),rng.randrange(1,i+1)))) for i in range(2,n))
            g=EvidenceRequirementGraph.for_contract(c,edges)
            # Every non-missing node cites all keys: this isolates propagation
            # from proof binding, which is tested separately above.
            keys=tuple(f'key-{i}' for i in range(n)); s={r.id:keys for r in reqs}
            t={r.id:TemporalResolution(r.id,'computed','day',False,keys) for r in reqs[2:]}
            missing={r.id for r in reqs if rng.random()<.2}; expected=set(missing)
            while True:
                before=set(expected)
                expected.update(node for node,parents in edges if any(p in before for p in parents))
                if expected==before:break
            self.assertEqual(set(g.propagate_missing(c,tuple(missing),s,t)),expected)
            self.assertEqual({gap.requirement_id for gap in g.next_gaps(c,tuple(expected),set())},expected&{'0','1'})


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        # Deliberately controlled candidate identity, not production provenance.
        mocked=patch.object(loop_module,'delivery_evidence_key',lambda x:digest((x.id,x.text,x.metadata)))
        mocked.start();self.addCleanup(mocked.stop)

    def test_default_model_reservation_remains_conservative(self):
        c=contract(temporal=False); b=Backend(c,(item('a'),item('b'))); called=[]
        async def reader(c,rs,a):
            called.append(a);return ReaderAssessment('should not run')
        result=asyncio.run(EvidenceResearchLoop(b,reader).answer(c))
        self.assertEqual((result.status,result.reason),('partial','model_call_budget_exhausted'))
        self.assertFalse(called)

    def test_invalid_host_declarations(self):
        c=contract(); b=Backend(c,())
        for x in (True,False,-1,2,'0',None,0.0):
            with self.subTest(x=x),self.assertRaises(ValueError):
                EvidenceResearchLoop(b,object(),reader_model_calls=x)
        with self.assertRaises(ValueError):EvidenceResearchLoop(b,object(),requirement_graph={})
        with self.assertRaises(ValueError):EvidenceResearchLoop(b,object(),planner=object(),requirement_graph=graph(c))

    def test_graph_mismatch_before_search(self):
        c=contract(); b=Backend(c,()); g=graph(c)
        with self.assertRaisesRegex(ValueError,'contract_mismatch'):
            asyncio.run(EvidenceResearchLoop(b,object(),requirement_graph=g).answer(replace(c,actor='different')))
        self.assertEqual(b.searches,[])

    def test_zero_model_budget_and_retained_transport_reservations(self):
        c=contract(temporal=False); b=Backend(c,(item('a'),item('b'))); allowances=[]
        async def read(c,rs,a):
            allowances.append(a)
            return ReaderAssessment('A and B supported',tuple(EvidenceUse(r.source_id,(r.key,)) for r in rs))
        r=asyncio.run(EvidenceResearchLoop(b,read,reader_model_calls=0).answer(c))
        self.assertEqual((r.status,r.model_calls,r.model_call_reservations),('answered',0,0))
        self.assertEqual(r.calls,4);self.assertGreater(r.reserved_tokens,0)
        self.assertEqual(allowances[0].max_model_calls,0);self.assertEqual(len(b.guards),2)

    def test_zero_model_reader_cannot_report_unreserved_model_call(self):
        c=contract(temporal=False); b=Backend(c,(item('a'),item('b')))
        async def read(c,rs,a):return ReaderAssessment('bad',model_calls=1,input_tokens=7,output_tokens=3)
        r=asyncio.run(EvidenceResearchLoop(b,read,reader_model_calls=0).answer(c))
        self.assertEqual((r.status,r.reason),('partial','unbudgeted_model_call'))
        self.assertEqual((r.model_calls,r.model_call_reservations,r.known_input_tokens,r.known_output_tokens),(1,0,7,3))
        self.assertIsNone(r.answer);self.assertFalse(r.evidence)

    def test_zero_model_reader_inconsistent_usage_is_not_accepted(self):
        c=contract(temporal=False);b=Backend(c,(item('a'),))
        async def read(c,rs,a):return ReaderAssessment('bad',input_tokens=1)
        r=asyncio.run(EvidenceResearchLoop(b,read,reader_model_calls=0).answer(c))
        self.assertEqual(r.reason,'inconsistent_model_free_usage');self.assertIsNone(r.answer)

    def test_transport_and_call_caps_still_enforced(self):
        async def read(c,rs,a):return ReaderAssessment('ok',tuple(EvidenceUse(r.source_id,(r.key,)) for r in rs))
        for c,reason in ((contract(temporal=False,tokens=64),'token_budget_exhausted'),
                         (contract(temporal=False,calls=3),'call_budget_exhausted')):
            b=Backend(c,(item('a'),item('b')))
            r=asyncio.run(EvidenceResearchLoop(b,read,reader_model_calls=0).answer(c))
            self.assertEqual((r.status,r.reason),('partial',reason));self.assertIsNone(r.answer)
            self.assertLessEqual(r.reserved_tokens,c.limits.max_reserved_tokens)

    def test_zero_model_wave_and_one_shot_recovery(self):
        c=contract(temporal=False); b=Backend(c,(item('a'),item('x'),item('b')),{'b':(item('a'),)})
        async def read(c,rs,a):
            self.assertEqual(a.max_model_calls,0)
            supports=tuple(EvidenceUse(r.source_id,(r.key,)) for r in rs if r.source_id in ('a','b'))
            missing=tuple(EvidenceGap(i) for i in ('a','b') if i not in {s.requirement_id for s in supports})
            return ReaderAssessment('A and B' if not missing else '',supports,missing)
        r=asyncio.run(EvidenceResearchLoop(b,read,reader_model_calls=0,reserve_research_budget=True).answer(c))
        self.assertEqual((r.status,r.model_calls,r.model_call_reservations),('answered',0,0))
        self.assertEqual([s[0] for s in b.searches],[None,'b',None])
        self.assertIn('scheduled_after_no_progress',[e.outcome for e in r.events if e.stage=='wave_recovery'])
        self.assertEqual(b.searches[0][2:4],(128,2))
        self.assertEqual(r.calls,8)

    def test_graph_blocks_derived_resolution_with_partial_premise_keys(self):
        c=contract(); b=Backend(c,(item('a'),item('b')))
        async def read(c,rs,a):
            keys=tuple(r.key for r in rs)
            return ReaderAssessment('',(EvidenceUse('a',keys[:1]),EvidenceUse('b',keys[1:]),EvidenceUse('join',keys)))
        async def resolve(c,rs,a):return (TemporalResolution('join','bad derived answer','day',False,(rs[0].key,)),)
        r=asyncio.run(EvidenceResearchLoop(b,read,temporal_resolver=resolve,reader_model_calls=0,
                                          requirement_graph=graph(c)).answer(c))
        self.assertEqual(r.reason,'dependency_frontier_exhausted');self.assertEqual(r.missing_requirements,('join',))
        self.assertEqual(len(b.searches),1);self.assertIsNone(r.answer)

    def test_derived_gap_routes_to_missing_leaf_even_if_reader_only_requests_join(self):
        c=contract(); b=Backend(c,(item('a'),),{'b':(item('b'),)})
        async def read(c,rs,a):
            s=tuple(EvidenceUse(r.source_id,(r.key,)) for r in rs)
            keys=tuple(r.key for r in rs)
            if len(s)==2:return ReaderAssessment('',(*s,EvidenceUse('join',keys)))
            return ReaderAssessment('',s,(EvidenceGap('join'),))
        async def resolve(c,rs,a):return (TemporalResolution('join','2 calendar days','day',False,tuple(r.key for r in rs)),)
        r=asyncio.run(EvidenceResearchLoop(b,read,temporal_resolver=resolve,reader_model_calls=0,
                                          requirement_graph=graph(c)).answer(c))
        self.assertEqual(r.status,'answered');self.assertEqual(r.model_call_reservations,0)
        self.assertEqual([s[0] for s in b.searches],[None,'b'])
        self.assertEqual([e.outcome for e in r.events if e.stage=='requirement_graph'],[graph(c).fingerprint])

    def test_premature_derived_support_never_invokes_resolver_before_leaf(self):
        c=contract();b=Backend(c,(item('a'),),{'b':(item('b'),)});resolution_inputs=[]
        async def read(c,rs,a):
            keys=tuple(r.key for r in rs)
            supported=tuple(EvidenceUse(r.source_id,(r.key,)) for r in rs)
            return ReaderAssessment('',(*supported,EvidenceUse('join',keys)))
        async def resolve(c,rs,a):
            resolution_inputs.append(tuple(r.source_id for r in rs))
            self.assertEqual(set(resolution_inputs[-1]),{'a','b'})
            return (TemporalResolution('join','2 calendar days','day',False,tuple(r.key for r in rs)),)
        r=asyncio.run(EvidenceResearchLoop(b,read,temporal_resolver=resolve,reader_model_calls=0,
                                          requirement_graph=graph(c)).answer(c))
        self.assertEqual(r.status,'answered');self.assertEqual(resolution_inputs,[('a','b')])
        self.assertEqual([s[0] for s in b.searches],[None,'b'])

    def test_invalid_reader_gap_still_rejected(self):
        c=contract();b=Backend(c,(item('a'),))
        async def read(c,rs,a):return ReaderAssessment('',(),(EvidenceGap('foreign'),))
        r=asyncio.run(EvidenceResearchLoop(b,read,reader_model_calls=0,requirement_graph=graph(c)).answer(c))
        self.assertEqual(r.reason,'invalid_gap_plan');self.assertEqual(len(b.searches),1)

    def test_semantic_route_still_requires_model_budget(self):
        c=contract();c=replace(c,requirements=(replace(c.requirements[0],allowed_routes=('semantic',)),*c.requirements[1:]))
        b=Backend(c,(item('b'),));b.semantic_model_calls=1
        async def read(c,rs,a):return ReaderAssessment('',(EvidenceUse('b',(rs[0].key,)),))
        r=asyncio.run(EvidenceResearchLoop(b,read,reader_model_calls=0,requirement_graph=graph(c)).answer(c))
        self.assertEqual(r.reason,'model_call_budget_exhausted');self.assertEqual(len(b.searches),1)

    def test_model_backed_planner_still_requires_its_reservation(self):
        c=contract(temporal=False);b=Backend(c,(item('a'),)); called=[]
        async def read(c,rs,a):return ReaderAssessment('',(EvidenceUse('a',(rs[0].key,)),),(EvidenceGap('b'),))
        async def planner(*args):called.append(True)
        r=asyncio.run(EvidenceResearchLoop(b,read,planner=planner,reader_model_calls=0).answer(c))
        self.assertEqual(r.reason,'model_call_budget_exhausted');self.assertFalse(called)

    def test_reviewed_day_join_zero_model_end_to_end_and_mutations(self):
        async def run(mode):
            catalog=Catalog();store=Store();snap=await snapshot(store,catalog)
            reviewed=compile_reviewed_day_join(snap,approve(snap),limits=ResearchLimits(max_model_calls=0))
            plan=reviewed.plan;c=plan.contract
            g=EvidenceRequirementGraph.for_contract(c,((plan.relation_id,tuple(rid for rid,_ in plan.operands)),))
            a=item('a','Cobalt rehearsal 2024-02-28');b=item('b','Amber launch 2024-03-01')
            first=(a,) if mode=='followup' else (a,b)
            if mode=='conflict':first+=(item('conflict','Rehearsal 2024-02-27'),)
            backend=Backend(c,first,{plan.operands[1][0]:(b,)})
            typed=ReviewedDayJoinReader(reviewed,witnesses,catalog=catalog,store=store)
            async def read(c,rs,allowance):
                self.assertEqual(allowance.max_model_calls,0)
                assessed=await typed(c,rs,allowance)
                if len(assessed.supports)==3:
                    if mode=='erase':backend.revoked.add('b')
                    if mode=='alias':store.matches['alex-lab']=()
                return assessed
            r=await EvidenceResearchLoop(backend,read,temporal_resolver=typed.resolve,reader_model_calls=0,
                         requirement_graph=g,reserve_research_budget=True).answer(c)
            self.assertEqual((r.model_calls,r.model_call_reservations),(0,0))
            self.assertFalse(r.entailment_verified)
            if mode in ('complete','followup'):
                self.assertEqual(r.status,'answered');self.assertIn('2 calendar days',r.answer)
                self.assertEqual(len(backend.searches),1 if mode=='complete' else 2)
            else:
                self.assertEqual(r.status,'partial');self.assertIsNone(r.answer);self.assertFalse(r.evidence)
            return r
        for mode in ('complete','followup','erase','alias','conflict'):
            with self.subTest(mode=mode):asyncio.run(run(mode))
