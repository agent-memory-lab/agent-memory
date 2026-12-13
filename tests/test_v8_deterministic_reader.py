"""Host-owned zero-model reader reservation; controlled backend/guard tests."""
import asyncio
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import patch

from agent_memory.domain import MemoryBundle, MemoryCapabilities, MemoryItem, MemoryKind, MemoryQuery, MemoryScope
from agent_memory.retrieval import evidence_research as loop_module
from agent_memory.retrieval.evidence_research import (
    EvidenceResearchLoop, EvidenceGap, EvidenceRequirement, EvidenceUse,
    QueryContract, ReaderAssessment, ResearchLimits, ResearchPlan,
)
from agent_memory.retrieval.evidence_research_contracts import FinalizedEvidence, RetrievalBatch, digest
from agent_memory.retrieval.packing import token_estimate


def contract(*, models=0, **limits):
    return QueryContract(
        MemoryQuery(MemoryScope('reader-budget'), 'alpha beta', limit=8, token_budget=256,
                    include_current_state=False, request_id='reader-budget-test'),
        (EvidenceRequirement('a','alpha'),EvidenceRequirement('b','beta')),
        limits=ResearchLimits(max_model_calls=models, **limits),
    )


def item(key):
    return MemoryItem(key, MemoryKind.EVENT, key*40, 1.0, datetime(2026,12,12,tzinfo=UTC), {})


def bundle(items):
    items=tuple(items)
    return MemoryBundle((),items,(),(),(),sum(token_estimate(x.text) for x in items),{},MemoryCapabilities())


class Backend:
    guard_reader_input=True
    supports_history=False
    reader_budget=None
    semantic_model_calls=1
    def __init__(self, *, initial=('a',), targeted=('b',), recovered=('a','b'), disable_guard=False):
        self.initial,self.targeted,self.recovered=initial,targeted,recovered
        self.disable_guard=disable_guard
        self.searches=[]; self.guards=[]; self.revoked=set(); self.allowances=[]
    async def search(self,c,r,route,allowance):
        ids=self.targeted if r else self.recovered if self.searches else self.initial
        self.searches.append((r.id if r else None,route,c.query.token_budget,allowance.max_model_calls))
        if self.disable_guard: self.guard_reader_input=False
        return RetrievalBatch(bundle(item(k) for k in ids if k not in self.revoked))
    async def finalize(self,c,bundles,receipts,allowance):
        self.guards.append(c.fingerprint)
        return FinalizedEvidence(tuple(bundle(x for x in b.relevant_memories if x.id not in self.revoked) for b in bundles),receipts)
    async def reader(self,c,records,allowance):
        self.allowances.append(allowance.max_model_calls)
        ids={x.source_id:x.key for x in records}
        return ReaderAssessment('answer',tuple(EvidenceUse(r.id,(ids[r.id],)) for r in c.requirements if r.id in ids),
                                tuple(EvidenceGap(r.id,r.allowed_routes[0]) for r in c.requirements if r.id not in ids))


def run(c,b,*,reader=None,**opts):
    # This is a controlled evidence-key/guard fixture, not production provenance.
    with patch.object(loop_module,'delivery_evidence_key',lambda x:digest((x.id,x.text,x.metadata))):
        return asyncio.run(EvidenceResearchLoop(b,reader or b.reader,**opts).answer(c))


class DeterministicReaderTests(unittest.TestCase):
    def test_zero_budget_is_explicit(self):
        c=contract(); b=Backend(initial=('a','b'))
        r=run(c,b);self.assertEqual(r.reason,'model_call_budget_exhausted');self.assertEqual(b.allowances,[])
        r=run(c,Backend(initial=('a','b')),reader_model_calls=0)
        self.assertEqual((r.status,r.model_call_reservations,r.model_calls),('answered',0,0))

    def test_same_work_preserves_transport_and_guards(self):
        c=contract(models=2); a,b=Backend(),Backend()
        baseline=run(c,a,reserve_research_budget=True)
        revised=run(c,b,reserve_research_budget=True,reader_model_calls=0)
        self.assertEqual(baseline.status,'answered');self.assertEqual(revised.status,'answered')
        self.assertEqual(baseline.evidence,revised.evidence)
        self.assertEqual((baseline.calls,baseline.reserved_tokens),(revised.calls,revised.reserved_tokens))
        self.assertEqual(a.searches,b.searches);self.assertEqual(a.guards,b.guards)
        self.assertEqual(a.allowances,[1,1]);self.assertEqual(b.allowances,[0,0])
        self.assertEqual((baseline.model_call_reservations,revised.model_call_reservations),(2,0))

    def test_wave_admission_and_recovery_with_no_model_quota(self):
        b=Backend(targeted=('a',));c=contract()
        r=run(c,b,reserve_research_budget=True,reader_model_calls=0)
        self.assertEqual(r.status,'answered');self.assertEqual(r.calls,8)
        self.assertEqual(b.allowances,[0,0]);self.assertEqual(r.model_call_reservations,0)
        self.assertEqual([x[0] for x in b.searches],[None,'b',None])
        self.assertEqual([x[2] for x in b.searches],[128,246,256])

    def test_false_model_report_fails_closed(self):
        b=Backend(initial=('a','b'))
        async def reader(c,records,a):
            self.assertEqual(a.max_model_calls,0)
            return replace(await b.reader(c,records,a),model_calls=1)
        r=run(contract(),b,reader=reader,reader_model_calls=0)
        self.assertEqual((r.status,r.reason,r.answer,r.evidence),('partial','unbudgeted_model_call',None,()))

    def test_planner_reservation_not_waived(self):
        b=Backend();called=[]
        async def planner(c,assessment,records,a):
            called.append(a.max_model_calls);return ResearchPlan(assessment.gaps)
        r=run(contract(),b,planner=planner,reader_model_calls=0)
        self.assertEqual(r.reason,'model_call_budget_exhausted');self.assertEqual(called,[])
        b=Backend();r=run(contract(models=1),b,planner=planner,reader_model_calls=0)
        self.assertEqual(r.status,'answered');self.assertEqual(called,[1]);self.assertEqual(r.model_call_reservations,1)

    def test_semantic_reservation_not_waived(self):
        c=contract(); c=replace(c,requirements=(c.requirements[0],replace(c.requirements[1],allowed_routes=('semantic',))))
        b=Backend();r=run(c,b,reader_model_calls=0)
        self.assertEqual(r.reason,'model_call_budget_exhausted');self.assertEqual(len(b.searches),1)
        b=Backend();r=run(replace(c,limits=replace(c.limits,max_model_calls=1)),b,reader_model_calls=0)
        self.assertEqual(r.status,'answered');self.assertEqual(b.searches[-1][-1],1);self.assertEqual(r.model_call_reservations,1)

    def test_input_guard_required_and_cannot_disappear_after_search(self):
        b=Backend();b.guard_reader_input=False
        with self.assertRaisesRegex(ValueError,'deterministic_reader_requires_input_guard'):
            EvidenceResearchLoop(b,b.reader,reader_model_calls=0)
        b=Backend(initial=('a','b'),disable_guard=True)
        r=run(contract(),b,reader_model_calls=0)
        self.assertEqual(r.reason,'deterministic_reader_requires_input_guard');self.assertEqual(b.allowances,[])

    def test_erasure_before_final_still_rejected(self):
        b=Backend(initial=('a','b'))
        async def reader(c,records,a):
            r=await b.reader(c,records,a);b.revoked.add('b');return r
        r=run(contract(),b,reader=reader,reader_model_calls=0)
        self.assertEqual((r.status,r.reason,r.evidence),('partial','evidence_changed_before_delivery',()))
        self.assertEqual(len(b.guards),2)

    def test_transport_round_and_call_caps_still_binding(self):
        for kw,reason in [(dict(max_reserved_tokens=64),'token_budget_exhausted'),(dict(max_calls=2),'call_budget_exhausted'),(dict(max_rounds=1),'round_budget_exhausted')]:
            with self.subTest(kw=kw):
                r=run(contract(**kw),Backend(),reader_model_calls=0)
                self.assertEqual((r.status,r.reason,r.evidence),('partial',reason,()))

    def test_invalid_model_modes(self):
        for value in (True,False,-1,2,None,0.0,'0'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError,'invalid_reader_model_calls'):
                b=Backend();EvidenceResearchLoop(b,b.reader,reader_model_calls=value)
