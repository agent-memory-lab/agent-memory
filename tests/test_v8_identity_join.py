"""Bounded compiler and reviewed-identity contracts; no live provider."""
import asyncio
import random
import unittest
from dataclasses import replace
from datetime import datetime, UTC
from hashlib import sha256

from agent_memory.domain import MemoryScope, MemoryQuery
from agent_memory.ontology.model import OntologyEntityCandidates
from agent_memory.ontology.registry import OntologyActivation
from agent_memory.retrieval.evidence_research_contracts import CallAllowance, EvidenceRecord
from agent_memory.retrieval.identity_join import (
    EntityEventRequest, HostIdentityReview, IdentitySnapshot, ReviewedDayJoinReader,
    compile_reviewed_day_join, identity_snapshot_is_current, read_identity_snapshot,
)
from agent_memory.retrieval.temporal_join import DateWitness

SCOPE = MemoryScope('identity-join', user_id='alice', session_id='one')
ACTIVATION = OntologyActivation('project.test', '1.0.0', 'a'*64, 1)
QUERY = MemoryQuery(SCOPE, 'Calendar days from cobalt rehearsal to amber launch',
                    include_current_state=False, token_budget=2048, request_id='test-query')
REQUESTS = (EntityEventRequest(('Alex', 'alex-lab'), 'rehearsal', 'cobalt rehearsal'),
            EntityEventRequest(('person:a',), 'launch', 'amber launch'))


class Catalog:
    def __init__(self): self.activation = ACTIVATION
    async def active(self, scope, ontology_id): return self.activation


class Store:
    def __init__(self):
        self.index_id = 'test-index'
        self.matches = {'Alex': ('person:a', 'person:b'), 'alex-lab': ('person:a',),
                        'person:a': ('person:a',)}
        self.calls = []
        self.incomplete = set()
    async def index_identity(self): return self.index_id
    async def find_entity_candidates(self, scope, reference, *, ontology_id, ontology_version, max_scan):
        self.calls.append((scope, reference, ontology_id, ontology_version, max_scan))
        complete = reference not in self.incomplete
        ids = self.matches.get(reference, ()) if complete else ()
        return OntologyEntityCandidates(scope, ontology_id, ontology_version, ids, complete)


async def snapshot(store=None, catalog=None, requests=REQUESTS, query=QUERY, **kwargs):
    return await read_identity_snapshot(query, requests, actor='host', ontology_id=ACTIVATION.ontology_id,
                                        catalog=catalog or Catalog(), store=store or Store(), **kwargs)


def approve(snap, ids=('person:a','person:a')):
    return HostIdentityReview(snap.fingerprint, ids, 'host-reviewed-42')


def record(source, text):
    return EvidenceRecord(
        key=sha256(source.encode()).hexdigest(), source_id=source, text=text,
        text_sha256=sha256(text.encode()).hexdigest(), source_revision='v1')


def witnesses(plan, records):
    found = []
    by_source = {'a': (0,'2024-02-28'), 'b': (1,'2024-03-01'), 'conflict': (0,'2024-02-27')}
    for r in records:
        if r.source_id in by_source:
            i, day = by_source[r.source_id]
            found.append(DateWitness.bind(plan, plan.operands[i][0], r, offset=r.text.index(day), day=day))
    return tuple(found)


class IdentityJoinTests(unittest.TestCase):
    def test_intersection_and_explicit_host_review(self):
        s = asyncio.run(snapshot())
        self.assertEqual(s.endpoint(0), ('candidate', ('person:a',)))
        self.assertEqual(s.endpoint(1), ('candidate', ('person:a',)))
        with self.assertRaisesRegex(ValueError, 'review_binding'):
            compile_reviewed_day_join(s, None)
        p = compile_reviewed_day_join(s, approve(s))
        self.assertEqual((p.plan.first.entity_id, p.plan.second.entity_id), ('person:a','person:a'))
        self.assertEqual(p.plan.contract.query, QUERY)

    def test_ambiguous_requires_selected_candidate(self):
        reqs = (replace(REQUESTS[0], references=('Alex',)), REQUESTS[1])
        s = asyncio.run(snapshot(requests=reqs))
        self.assertEqual(s.endpoint(0), ('ambiguous', ('person:a','person:b')))
        with self.assertRaisesRegex(ValueError, 'unresolved_identity'):
            compile_reviewed_day_join(s, approve(s, ('person:c','person:a')))
        p = compile_reviewed_day_join(s, approve(s, ('person:b','person:a')))
        self.assertEqual(p.plan.first.entity_id, 'person:b')

    def test_unknown_conflict_incomplete_do_not_compile(self):
        for state in ('unknown','conflict','incomplete'):
            with self.subTest(state=state):
                store=Store()
                if state=='unknown': store.matches['alex-lab']=()
                elif state=='conflict': store.matches['alex-lab']=('person:c',)
                else: store.incomplete.add('alex-lab')
                s=asyncio.run(snapshot(store=store))
                self.assertEqual(s.endpoint(0),(state,()))
                with self.assertRaisesRegex(ValueError,'unresolved_identity'):
                    compile_reviewed_day_join(s,approve(s))

    def test_review_cannot_cross_query_actor_or_scope(self):
        s=asyncio.run(snapshot()); review=approve(s)
        for changed in (replace(s,query=replace(QUERY,request_id='other')),
                        replace(s,actor='other')):
            with self.assertRaisesRegex(ValueError,'review_binding'):
                compile_reviewed_day_join(changed,review)
        foreign=replace(SCOPE,user_id='bob')
        with self.assertRaisesRegex(ValueError,'scoped_entity_candidates'):
            replace(s,query=replace(QUERY,scope=foreign))

    def test_malformed_candidate_scope_version_duplicates_and_incomplete(self):
        s=asyncio.run(snapshot()); ref,c=s.candidates[0]
        for bad in (replace(c,scope=MemoryScope('foreign')),replace(c,ontology_version='2'),
                    replace(c,entity_ids=('person:a','person:a')),replace(c,complete=False)):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError,'scoped_entity_candidates'):
                    replace(s,candidates=((ref,bad),*s.candidates[1:]))

    def test_lookup_deduplicates_refs_and_preserves_scope(self):
        st=Store(); r=(REQUESTS[0],replace(REQUESTS[1],references=('Alex',)))
        s=asyncio.run(snapshot(store=st,requests=r,max_scan=12))
        self.assertEqual(len(st.calls),2)
        self.assertEqual({(x[0],x[2],x[3],x[4]) for x in st.calls},
                         {(SCOPE,ACTIVATION.ontology_id,ACTIVATION.version,12)})
        self.assertEqual(s.endpoint(1)[0],'ambiguous')

    def test_historical_query_refused_before_lookup(self):
        st=Store()
        with self.assertRaisesRegex(ValueError,'historical_identity_lookup_unsupported'):
            asyncio.run(snapshot(store=st,query=replace(QUERY,known_at=datetime.now(UTC))))
        self.assertEqual(st.calls,[])

    def test_stale_candidate_frontier_activation_and_index(self):
        async def run():
            for changed in ('candidate','activation','index','incomplete'):
                st,cat=Store(),Catalog(); s=await snapshot(st,cat)
                self.assertTrue(await identity_snapshot_is_current(s,catalog=cat,store=st))
                if changed=='candidate': st.matches['Alex']=('person:a','person:b','person:c')
                elif changed=='activation': cat.activation=replace(ACTIVATION,generation=2)
                elif changed=='index': st.index_id='replacement'
                else: st.incomplete.add('alex-lab')
                self.assertFalse(await identity_snapshot_is_current(s,catalog=cat,store=st))
        asyncio.run(run())

    def test_invalid_scope_and_activation_rejected_before_scan(self):
        st=Store();cat=Catalog()
        with self.assertRaisesRegex(ValueError,'typed_memory_query_and_scope'):
            asyncio.run(snapshot(st,cat,query=replace(QUERY,scope='bad')))
        self.assertEqual(st.calls,[])
        for bad in (None,replace(ACTIVATION,generation=True),replace(ACTIVATION,digest='bad')):
            cat.activation=bad
            with self.assertRaises(ValueError): asyncio.run(snapshot(st,cat))
        self.assertEqual(st.calls,[])

    def test_lookup_order_normalized_not_membership(self):
        st=Store();st.matches['Alex']=('person:b','person:a')
        s=asyncio.run(snapshot(st))
        self.assertEqual(dict(s.candidates)['Alex'].entity_ids,('person:a','person:b'))
        st.matches['Alex']=('person:a','person:a')
        with self.assertRaisesRegex(ValueError,'scoped_entity_candidates'):
            asyncio.run(snapshot(st))

    def test_activation_changes_during_lookup(self):
        cat=Catalog(); st=Store(); original=st.find_entity_candidates
        async def change(*args,**kwargs):
            r=await original(*args,**kwargs); cat.activation=replace(ACTIVATION,generation=2); return r
        st.find_entity_candidates=change
        with self.assertRaisesRegex(ValueError,'ontology_changed_during_lookup'):
            asyncio.run(snapshot(st,cat))

    def test_index_changes_during_lookup(self):
        st=Store(); original=st.find_entity_candidates
        async def change(*args,**kwargs):
            r=await original(*args,**kwargs);st.index_id='replacement';return r
        st.find_entity_candidates=change
        with self.assertRaisesRegex(ValueError,'ontology_changed_during_lookup'):
            asyncio.run(snapshot(st))

    def test_random_intersection_against_independent_reference(self):
        rng=random.Random(42); universe=tuple(f'e:{n}' for n in range(9));s=asyncio.run(snapshot())
        for _ in range(300):
            values=[tuple(v for v in universe if rng.randrange(2)) for _ in s.candidates]
            by_ref=dict(zip((x[0] for x in s.candidates),values))
            c=tuple((ref,replace(old,entity_ids=by_ref[ref])) for ref,old in s.candidates)
            p=replace(s,candidates=c)
            for i,req in enumerate(p.requests):
                groups=[by_ref[r] for r in req.references]
                expected=tuple(v for v in universe if all(v in g for g in groups))
                status='unknown' if any(not g for g in groups) else 'conflict' if not expected else 'candidate' if len(expected)==1 else 'ambiguous'
                self.assertEqual(p.endpoint(i),(status,expected))

    def test_reader_supports_only_verified_operand_keys(self):
        async def run():
            st,cat=Store(),Catalog(); s=await snapshot(st,cat); p=compile_reviewed_day_join(s,approve(s))
            r=ReviewedDayJoinReader(p,witnesses,catalog=cat,store=st)
            a=record('a','rehearsal 2024-02-28'); b=record('b','launch 2024-03-01'); noise=record('other','2024-01-01')
            reader_allow=CallAllowance('reader', 2000, 512, 1, 2000)
            first=await r(p.plan.contract,(a,noise),reader_allow)
            self.assertEqual([(x.requirement_id,x.evidence_keys) for x in first.supports],[(p.plan.operands[0][0],(a.key,))])
            self.assertEqual([x.requirement_id for x in first.gaps],[p.plan.operands[1][0]])
            second=await r(p.plan.contract,(a,b,noise),reader_allow)
            self.assertEqual(len(second.supports),3); self.assertEqual(second.model_calls,0)
            self.assertEqual(set(second.supports[-1].evidence_keys),{a.key,b.key})
            resolved=await r.resolve(p.plan.contract,(a,b,noise),CallAllowance('time',2000,0,0,2000))
            self.assertIn('2 calendar days',resolved[0].value)
        asyncio.run(run())

    def test_reader_conflict_fails_without_answer(self):
        async def run():
            st,cat=Store(),Catalog();s=await snapshot(st,cat);p=compile_reviewed_day_join(s,approve(s))
            r=ReviewedDayJoinReader(p,witnesses,catalog=cat,store=st)
            records=(record('a','2024-02-28'),record('b','2024-03-01'),record('conflict','2024-02-27'))
            with self.assertRaisesRegex(ValueError,'host_day_join_conflict'):
                await r(p.plan.contract,records,CallAllowance('reader',2000,512,1,2000))
        asyncio.run(run())

    def test_stale_snapshot_refuses_resolver(self):
        async def run():
            st,cat=Store(),Catalog();s=await snapshot(st,cat);p=compile_reviewed_day_join(s,approve(s))
            r=ReviewedDayJoinReader(p,witnesses,catalog=cat,store=st)
            st.matches['alex-lab']=()
            with self.assertRaisesRegex(ValueError,'identity_snapshot_changed'):
                await r.resolve(p.plan.contract,(record('a','2024-02-28'),record('b','2024-03-01')),
                                CallAllowance('time',2000,0,0,2000))
        asyncio.run(run())


if __name__=='__main__': unittest.main()
