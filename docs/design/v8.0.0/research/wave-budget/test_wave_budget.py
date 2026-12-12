"""Isolated execution of the exact original and modified research loop.

Real source: evidence_research.py, evidence_research_contracts.py, and exact
packing.token_estimate implementation. Domain/storage/guard/reader ports are
minimal deterministic doubles, NOT actual kernel integration or benchmark QA.
"""
import asyncio
import importlib.util
import json
import random
import sys
import types
import unittest
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from hashlib import sha1
from pathlib import Path

ROOT = Path(__file__).parent
PRE = ROOT / 'preimage/src/agent_memory/retrieval'
POST = ROOT / 'postimage/src/agent_memory/retrieval'


def install(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m
    return m


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


def blob(p):
    data=p.read_bytes()
    return sha1(f'blob {len(data)}\0'.encode()+data).hexdigest()


@dataclass(frozen=True)
class MemoryScope:
    tenant_id: str = 'research-test'
    session_id: str = 'one'


@dataclass(frozen=True)
class MemoryQuery:
    scope: MemoryScope
    text: str
    limit: int = 4
    token_budget: int = 256
    include_current_state: bool = False
    channels: tuple = ('semantic', 'episodic', 'procedural')
    request_id: str = 'fixed-request'
    run_id: str | None = None
    policy_version: str = 'state-first-rrf-v1'
    trace_enabled: bool = True
    valid_at: datetime | None = None
    known_at: datetime | None = None

    def __post_init__(self):
        if not 1 <= self.limit <= 100 or self.token_budget < 64:
            raise ValueError('query bounds')


@dataclass(frozen=True)
class Item:
    id: str
    text: str
    metadata: dict = field(default_factory=dict)
    occurred_at: datetime | None = None


@dataclass(frozen=True)
class MemoryBundle:
    current_state: tuple = ()
    relevant_memories: tuple = ()
    episodes: tuple = ()
    procedures: tuple = ()


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      default=lambda x: x.isoformat() if isinstance(x, datetime) else asdict(x))


# Exact implementation from packing.py at blob 7e1572d8d07336210025e85ca71644c0dd87e263.
def token_estimate(text: str) -> int:
    ascii_chars = sum(ord(char) < 128 for char in text)
    return max(1, (ascii_chars + 3) // 4 + len(text) - ascii_chars)


install('agent_memory', __path__=[])
install('agent_memory.retrieval', __path__=[])
install('agent_memory.domain', MemoryScope=MemoryScope, MemoryQuery=MemoryQuery,
        MemoryBundle=MemoryBundle, canonical_json=canonical_json)
# This key binding is a TEST DOUBLE. The repository's guard is not imported.
install('agent_memory.retrieval.delivery_guard',
        delivery_evidence_key=lambda x: canonical_json((x.id, x.text, x.metadata)))
install('agent_memory.retrieval.packing', token_estimate=token_estimate)
install('agent_memory.retrieval.coverage_plan', question_time_reference=lambda _: {})
assert blob(PRE/'evidence_research.py') == '5f4355d5cc330486067d6f01614b5c06b51a16f4'
assert blob(PRE/'evidence_research_contracts.py') == 'cac9c33cfb30bf003e903c773145e44c97477cf6'
C = load('agent_memory.retrieval.evidence_research_contracts', PRE/'evidence_research_contracts.py')
OLD = load('agent_memory.retrieval.evidence_research_original', PRE/'evidence_research.py')
NEW = load('agent_memory.retrieval.evidence_research_modified', POST/'evidence_research.py')
SCOPE=MemoryScope()


def query(*, requirements=None, budget=256, items=4, limit=4, rounds=3, **kwargs):
    return C.QueryContract(MemoryQuery(SCOPE, 'first and second', limit=limit,
                                       token_budget=budget, **kwargs),
                           requirements or (C.EvidenceRequirement('A','first'),
                                            C.EvidenceRequirement('B','second')),
                           limits=C.ResearchLimits(max_evidence_items=items,max_rounds=rounds))


def item(key, tokens=64):
    return Item(key, (key+' ')*2 + 'x'*(tokens*4-len((key+' ')*2)))


def bundle(items):
    return MemoryBundle(relevant_memories=tuple(items))


class Backend:
    guard_reader_input=True
    reader_budget=None
    bound_scope=SCOPE
    supports_history=False
    semantic_model_calls=0

    def __init__(self, initial=None, targeted=None, *, overrun=False, receipt=False):
        self.initial=initial if initial is not None else [item('A'),item('X'),item('Y'),item('Z')]
        self.targeted=targeted if targeted is not None else {'B':[item('B')]}
        self.overrun=overrun
        self.receipt=receipt
        self.searches=[]
        self.guard_fingerprints=[]
        self.revoked=set()
        self.readers=[]

    async def search(self, c, req, route, allowance):
        self.searches.append((req.id if req else None, c.query.token_budget, c.query.limit,
                              c.fingerprint, allowance.max_output_tokens))
        candidates=self.initial if req is None else self.targeted.get(req.id, [])
        selected=[]
        for candidate in candidates:
            if self.overrun or (len(selected)<c.query.limit and
                sum(token_estimate(x.text) for x in selected)+token_estimate(candidate.text)<=c.query.token_budget):
                selected.append(candidate)
        receipts=()
        if self.receipt:
            receipts=(C.CoverageReceipt('A',c.fingerprint,'test','0'*64,(),(),'host','1'*64),)
        return C.RetrievalBatch(bundle(selected), receipts)

    async def finalize(self,c,bundles,receipts,allowance):
        self.guard_fingerprints.append(c.fingerprint)
        return C.FinalizedEvidence(tuple(bundle(x for x in b.relevant_memories if x.id not in self.revoked)
                                         for b in bundles), tuple(receipts))

    async def reader(self,c,records,allowance):
        self.readers.append((c.fingerprint, tuple(r.source_id for r in records)))
        support=[]
        gaps=[]
        for req in c.requirements:
            keys=tuple(r.key for r in records if req.id == r.source_id)
            if keys: support.append(C.EvidenceUse(req.id,keys))
            else: gaps.append(C.EvidenceGap(req.id,req.allowed_routes[0]))
        return C.ReaderAssessment('both facts' if not gaps else '',tuple(support),tuple(gaps))


def run(c, backend, *, enabled=True, original=False, reader=None, **kw):
    cls=OLD.EvidenceResearchLoop if original else NEW.EvidenceResearchLoop
    opts={} if original else {'reserve_research_budget':enabled}
    return asyncio.run(cls(backend, reader or backend.reader, **opts, **kw).answer(c))


class WaveBudgetTests(unittest.TestCase):
    def test_source_verified_failure_and_repair(self):
        c=query(); old_backend=Backend(); new_backend=Backend()
        old=run(c,old_backend,original=True); new=run(c,new_backend)
        self.assertEqual((old.status,old.reason),('partial','evidence_budget_exhausted'))
        self.assertEqual((new.status,new.answer),('answered','both facts'))
        self.assertEqual([x[:3] for x in old_backend.searches],[(None,256,4),('B',256,4)])
        self.assertEqual([x[:3] for x in new_backend.searches],[(None,128,2),('B',128,2)])
        self.assertEqual((old.calls,new.calls),(4,7))
        self.assertEqual((old.model_calls,new.model_calls),(0,0))
        self.assertEqual((old.model_call_reservations,new.model_call_reservations),(1,2))
        self.assertEqual([r.source_id for r in new.evidence],['A','X','B'])
        self.assertLessEqual(sum(token_estimate(r.text) for r in new.evidence),256)
        self.assertEqual(new_backend.guard_fingerprints,[c.fingerprint]*3)
        self.assertEqual([fp for fp,_ in new_backend.readers],[c.fingerprint]*2)
        self.assertEqual([x[4] for x in new_backend.searches],[128,128])
        self.assertFalse(new.entailment_verified)

    def test_default_matches_original(self):
        c=query(); a,b=Backend(),Backend()
        x,y=run(c,a,original=True),run(c,b,enabled=False)
        self.assertEqual((x.status,x.reason,x.calls,x.reserved_tokens,x.model_calls),
                         (y.status,y.reason,y.calls,y.reserved_tokens,y.model_calls))
        self.assertEqual(a.searches,b.searches)
        self.assertEqual(a.readers,b.readers)

    def test_ineligible_fallback(self):
        c=query()
        variants=[replace(c,requirements=c.requirements[:1]),
                  replace(c,query=replace(c.query,include_current_state=True)),
                  replace(c,query=replace(c.query,valid_at=datetime.now(timezone.utc))),
                  replace(c,query=replace(c.query,known_at=datetime.now(timezone.utc))),
                  replace(c,query=replace(c.query,token_budget=127)),
                  replace(c,query=replace(c.query,limit=1)),
                  replace(c,limits=replace(c.limits,max_rounds=1)),
                  replace(c,limits=replace(c.limits,max_evidence_items=1)),
                  replace(c,registered_question='registered'),
                  replace(c,requirements=(c.requirements[0],C.EvidenceRequirement('B','second',allowed_routes=('native','semantic')))),
                  replace(c,requirements=(c.requirements[0],C.EvidenceRequirement('B','second',kind='absence',allowed_routes=('census',),coverage_domain='test')))]
        for v in variants:
            with self.subTest(v=v): self.assertFalse(NEW._reserve_waves(v,Backend()))
        b=Backend(); b.reader_budget=object()
        self.assertFalse(NEW._reserve_waves(c,b))
        b=Backend(); b.guard_reader_input=False
        self.assertFalse(NEW._reserve_waves(c,b))
        a,b=Backend(),Backend(); a.reader_budget=b.reader_budget=object()
        x,y=run(c,a,original=True),run(c,b)
        self.assertEqual((x.status,x.reason,x.calls),(y.status,y.reason,y.calls))
        self.assertEqual(a.searches,b.searches)

    def test_closed_empty_receipt_fingerprint_not_changed(self):
        c=query(requirements=(C.EvidenceRequirement('A','first'),
                              C.EvidenceRequirement('B','second','absence',('census',),'domain')))
        class Census(Backend):
            async def search(self,co,req,route,allowance):
                self.searches.append((co.fingerprint,co.query.token_budget,route))
                if req is None: return C.RetrievalBatch(bundle([item('A')]))
                self.assert_contract=co.fingerprint
                return C.RetrievalBatch(bundle([]),(C.CoverageReceipt(
                    'B',co.fingerprint,'domain','0'*64,(),(),'host','1'*64),))
            async def reader(self,co,records,allowance):
                a=C.EvidenceUse('A',tuple(r.key for r in records if r.source_id=='A'))
                if len(self.searches)==1: return C.ReaderAssessment(supports=(a,),gaps=(C.EvidenceGap('B','census'),))
                return C.ReaderAssessment(supports=(a,C.EvidenceUse('B',())))
        b=Census(); res=run(c,b)
        self.assertEqual(res.status,'answered')
        self.assertIn('No recorded rows in domain.',res.answer)
        self.assertEqual(b.searches,[(c.fingerprint,256,'native'),(c.fingerprint,256,'census')])
        self.assertEqual(res.coverage_receipts[0].contract_fingerprint,c.fingerprint)

    def test_over_budget_batch_fail_closed(self):
        b=Backend(overrun=True); r=run(query(),b)
        self.assertEqual(r.reason,'bounded_search_contract_exceeded')
        self.assertEqual(b.readers,[])
        self.assertEqual(r.evidence,())

    def test_unexpected_receipt_fail_closed(self):
        b=Backend(receipt=True); r=run(query(),b)
        self.assertEqual(r.reason,'unexpected_wave_coverage_receipt')
        self.assertEqual(b.readers,[])
        self.assertEqual(r.coverage_receipts,())

    def test_revocation_before_second_reader(self):
        b=Backend()
        original=b.search
        async def revoke(c,req,route,allowance):
            result=await original(c,req,route,allowance)
            if req: b.revoked.add('A')
            return result
        b.search=revoke
        res=run(query(),b)
        self.assertEqual(res.reason,'evidence_changed_before_reader')
        self.assertIsNone(res.answer)
        self.assertEqual(len(b.readers),1)

    def test_revocation_after_reader_blocks_final_delivery(self):
        b=Backend()
        async def reader(c,records,allowance):
            result=await b.reader(c,records,allowance)
            if not result.gaps: b.revoked.add('B')
            return result
        res=run(query(),b,reader=reader)
        self.assertEqual(res.reason,'evidence_changed_before_delivery')
        self.assertIsNone(res.answer)
        self.assertEqual(res.evidence,())

    def test_gap_deferred_when_new_evidence_exhausts_context(self):
        c=query(budget=192,items=5,limit=5,requirements=tuple(C.EvidenceRequirement(x,x) for x in 'ABC'))
        b=Backend(initial=[item('A',96)],targeted={'B':[item('B',64)],'C':[item('C',64)]})
        async def reader(co,records,allowance):
            by={r.source_id:r.key for r in records}
            if 'B' not in by:
                return C.ReaderAssessment(supports=(C.EvidenceUse('A',(by['A'],)),),
                    gaps=(C.EvidenceGap('B'),C.EvidenceGap('C')))
            # Constructed scenario: one new source supports two requirements.
            return C.ReaderAssessment('all three',(C.EvidenceUse('A',(by['A'],)),
                    C.EvidenceUse('B',(by['B'],)),C.EvidenceUse('C',(by['B'],))))
        res=run(c,b,reader=reader)
        self.assertEqual(res.status,'answered')
        self.assertEqual([x[:2] for x in b.searches],[(None,96),('B',64)])
        self.assertTrue(any(e.outcome=='context_capacity_exhausted' for e in res.events))

    def test_duplicate_evidence_stops(self):
        b=Backend(initial=[item('A')],targeted={'B':[item('A')]})
        res=run(query(),b)
        self.assertEqual(res.reason,'no_new_evidence')
        self.assertEqual(len(b.readers),1)
        self.assertEqual(len(b.searches),2)

    def test_final_slot_and_transport_budget_not_bypassed(self):
        c=query(); b=Backend()
        r=run(replace(c,limits=replace(c.limits,max_calls=6)),b)
        self.assertEqual(r.reason,'call_budget_exhausted'); self.assertLessEqual(r.calls,5)
        r=run(replace(c,limits=replace(c.limits,max_reserved_tokens=64)),Backend())
        self.assertEqual(r.reason,'token_budget_exhausted'); self.assertEqual(r.calls,0)

    def test_allocator_invariants(self):
        rng=random.Random(42)
        for _ in range(250):
            budget=rng.randint(128,32768); items=rng.randint(2,100); limit=rng.randint(2,100)
            c=query(budget=budget,items=items,limit=limit)
            first=NEW._wave_contract(c,(),initial=True,searches_left=1)
            self.assertEqual(first.query.token_budget,budget//2)
            self.assertLessEqual(first.query.limit,items//2)
            self.assertEqual(first.query.scope,c.query.scope)
            self.assertEqual(first.requirements,c.requirements)
            used=rng.randint(1,budget); records=(C.EvidenceRecord('x','x','a'*(4*used),'0'*64,None),)
            n=rng.randint(1,16); next_c=NEW._wave_contract(c,records,initial=False,searches_left=n)
            if budget-used<64: self.assertIsNone(next_c)
            else:
                self.assertGreaterEqual(next_c.query.token_budget,64)
                self.assertLessEqual(next_c.query.token_budget,budget-used)
                self.assertLessEqual(next_c.query.limit,items-1)
                self.assertLessEqual(next_c.query.limit,limit)
                self.assertEqual(next_c.query.scope,c.query.scope)

    def test_invalid_opt_in_type(self):
        with self.assertRaises(ValueError): NEW.EvidenceResearchLoop(Backend(),Backend().reader,reserve_research_budget=1)


if __name__=='__main__':
    unittest.main(verbosity=2)
