"""Proof graph contract tests with actual loop and controlled backend ports."""
import asyncio
import unittest
from dataclasses import asdict, replace
from unittest.mock import patch

from agent_memory.domain import MemoryScope
from agent_memory.retrieval import evidence_research as runtime
from agent_memory.retrieval.evidence_research_contracts import (
    EvidenceUse, EvidenceGap, ReaderAssessment, ResearchResult, TemporalResolution, digest,
)
from agent_memory.retrieval.evidence_proof import (
    ProvenResearchResult, compare_proven_results,
    input_digest, record_refs, validate_proven_result,
)
from test_v8_requirement_graph import Backend, contract, graph, item, bundle

CTX = digest(('reviewed-identity', 'policy-v1'))


def execute(c=None, *, initial=None, followup=None, value='2 calendar days',
            context=CTX, revoke=None, support_extra=False, backend_cls=Backend, opts=None,
            runtime_module=runtime, overlap=False):
    c = c or contract()
    a, b, x = (item('a', 'event A'), item('b', 'event B'), item('x', 'uncited processing input'))
    backend = backend_cls(c, (a,b,x) if initial is None else initial, followup)
    received = []

    async def read(c, records, allowance):
        received.append(tuple(records))
        rs = {r.source_id:r.key for r in records}
        s = [EvidenceUse(rid, (rs[rid],)) for rid in ('a','b') if rid in rs]
        missing = tuple(EvidenceGap(rid) for rid in ('a','b') if rid not in rs)
        if not missing:
            if support_extra and 'x' in rs:
                s[0] = EvidenceUse('a',(rs['a'],rs['x']))
            s.append(EvidenceUse('join', tuple(sorted({k for u in s for k in u.evidence_keys}))))
        if overlap:
            missing += (EvidenceGap('a'),)
        return ReaderAssessment('untrusted prose', tuple(s), missing)

    async def resolve(c, records, allowance):
        keys = tuple(r.key for r in records if r.source_id in (('a','b','x') if support_extra else ('a','b')))
        if revoke:
            backend.revoked.add(revoke)
        return (TemporalResolution('join',value,'day',False,keys),)

    extra = dict(opts or {})
    if context is not None:
        extra['proof_context_sha256'] = context
    with patch.object(runtime_module,'delivery_evidence_key',lambda x:digest((x.id,x.text,x.metadata))):
        result = asyncio.run(runtime_module.EvidenceResearchLoop(
            backend, read, temporal_resolver=resolve, reader_model_calls=0,
            requirement_graph=graph(c), **extra
        ).answer(c))
    return result, backend, received


class EvidenceProofTests(unittest.TestCase):
    def test_legacy_result_shape_and_default_behavior(self):
        r, b, _ = execute(context=None)
        self.assertIs(type(r), ResearchResult)
        self.assertNotIn('proof', asdict(r))
        self.assertEqual(r.status,'answered')
        p, bp, _ = execute()
        self.assertEqual((p.answer,p.calls,p.evidence,p.model_calls,p.reserved_tokens),
                         (r.answer,r.calls,r.evidence,r.model_calls,r.reserved_tokens))
        self.assertEqual(b.searches,bp.searches)
        self.assertEqual(b.guards,bp.guards)

    def test_success_proves_support_and_all_processing(self):
        r, backend, received = execute()
        self.assertIs(type(r), ProvenResearchResult)
        self.assertEqual(r.status,'answered')
        self.assertEqual(r.model_call_reservations,0)
        validate_proven_result(r)
        proof = r.proof
        keys = {record.source_id:record.key for record in r.evidence}
        self.assertEqual(dict(proof.content.processing_refs),dict(record_refs(r.evidence)))
        node = {n.requirement_id:n for n in proof.content.nodes}['join']
        self.assertEqual(node.parents,('a','b'))
        self.assertEqual(set(node.resolution_keys),{keys['a'],keys['b']})
        self.assertNotIn(keys['x'],node.evidence_keys)
        self.assertIn(keys['x'],dict(proof.content.processing_refs))
        self.assertEqual(proof.content.reader_input_digests,tuple(input_digest(x) for x in received))
        self.assertFalse(proof.validation.reusable_without_reexecution)
        self.assertFalse(r.entailment_verified)
        self.assertEqual(len(backend.guards),2)

    def test_uncited_erasure_regression_closed(self):
        for context in (None, CTX):
            with self.subTest(context=context):
                result, _, _ = execute(context=context, revoke='x')
                self.assertEqual(
                    (result.status, result.reason, result.answer, result.evidence),
                    ('partial', 'processing_evidence_changed_before_delivery', None, ()),
                )
                self.assertIs(type(result), ResearchResult)

    def test_contradictory_premise_stops_before_temporal_resolution(self):
        result, _, _ = execute(overlap=True)
        self.assertEqual(result.reason, 'contradictory_reader_assessment')
        self.assertEqual((result.status, result.evidence, result.answer), ('partial', (), None))
        self.assertIs(type(result), ResearchResult)
        self.assertFalse(any(e.stage in ('temporal_policy', 'delivery') for e in result.events))

    def test_support_erasure_remains_rejected(self):
        r, _, _ = execute(revoke='a')
        self.assertEqual((r.status,r.reason,r.answer,r.evidence),
                         ('partial','evidence_changed_before_delivery',None,()))

    def test_multiround_proof_keeps_previous_processing_inputs(self):
        a,b,x=item('a','event A'),item('b','event B'),item('x','old uncited context')
        r, backend, received = execute(initial=(a,x),followup={'b':(b,)})
        self.assertEqual(r.status,'answered')
        self.assertEqual([x[0] for x in backend.searches],[None,'b'])
        self.assertEqual(len(received),2)
        self.assertEqual(r.proof.content.reader_input_digests,tuple(input_digest(x) for x in received))
        self.assertEqual(len(r.proof.content.processing_refs),3)
        bad, _, _ = execute(initial=(a,x),followup={'b':(b,)},revoke='x')
        self.assertEqual(bad.reason,'processing_evidence_changed_before_delivery')

    def test_missing_support_does_not_produce_proof(self):
        r,_,_=execute(initial=(item('a','event A'),),followup={})
        self.assertEqual(r.status,'partial')
        self.assertIs(type(r),ResearchResult)
        self.assertIsNone(r.answer)

    def test_context_and_admission_require_explicit_deterministic_graph(self):
        c=contract(); b=Backend(c,())
        for opts in ({'proof_context_sha256':'bad','reader_model_calls':0,'requirement_graph':graph(c)},
                     {'proof_context_sha256':CTX,'reader_model_calls':0},
                     {'proof_context_sha256':CTX,'reader_model_calls':1,'requirement_graph':graph(c)}):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                runtime.EvidenceResearchLoop(b,object(),**opts)

    def test_reexecution_changes_validation_only(self):
        a,_,_=execute(); b,_,_=execute()
        self.assertEqual(a.proof.content,b.proof.content)
        self.assertNotEqual(a.proof.validation,b.proof.validation)
        c=compare_proven_results(a,b)
        self.assertEqual(c.disposition,'proof_only_after_reexecution')
        self.assertTrue(c.answer_unchanged and c.support_unchanged and c.processing_unchanged)
        self.assertFalse(c.reusable_without_reexecution)
        self.assertEqual(compare_proven_results(a,a).disposition,'same_observation')

    def test_same_text_different_citation_requires_support_update(self):
        a,_,_=execute(); b,_,_=execute(support_extra=True)
        c=compare_proven_results(a,b)
        self.assertEqual(c.disposition,'support_changed')
        self.assertTrue(c.answer_unchanged)
        self.assertFalse(c.support_unchanged)
        self.assertFalse(c.reusable_without_reexecution)

    def test_same_answer_changed_uncited_source_requires_processing_update(self):
        a,_,_=execute()
        b,_,_=execute(initial=(item('a','event A'),item('b','event B'),item('x','updated background')))
        c=compare_proven_results(a,b)
        self.assertEqual(c.disposition,'processing_changed')
        self.assertTrue(c.answer_unchanged and c.support_unchanged)
        self.assertFalse(c.processing_unchanged)
        self.assertFalse(c.reusable_without_reexecution)

    def test_input_order_not_ignored(self):
        a,_,_=execute(); b,_,_=execute(initial=(item('b','event B'),item('a','event A'),item('x','uncited processing input')))
        self.assertEqual(a.proof.content.processing_refs,b.proof.content.processing_refs)
        self.assertNotEqual(a.proof.content.reader_input_digests,b.proof.content.reader_input_digests)
        self.assertEqual(compare_proven_results(a,b).disposition,'processing_changed')

    def test_answer_context_scope_and_unproven_changes(self):
        a,_,_=execute()
        b,_,_=execute(value='3 calendar days')
        self.assertEqual(compare_proven_results(a,b).disposition,'content_changed')
        b,_,_=execute(context=digest('new review'))
        self.assertEqual(compare_proven_results(a,b).disposition,'recompute_context_changed')
        c=contract(); c=replace(c,query=replace(c.query,scope=MemoryScope('foreign')))
        b,_,_=execute(c)
        self.assertEqual(compare_proven_results(a,b).disposition,'recompute_context_changed')
        b,_,_=execute(revoke='x')
        self.assertEqual(compare_proven_results(a,b).disposition,'invalidate_unproven')

    def test_unchanged_topk_cannot_certify_unseen_frontier(self):
        pool=(item('a','event A'),item('b','event B'),item('x','background'),item('y','more background'))
        before,_,_=execute(initial=pool)
        after,_,_=execute(initial=(*pool,item('new','possibly conflicting source outside top-k')))
        self.assertEqual(before.proof.content,after.proof.content)
        decision=compare_proven_results(before,after)
        self.assertEqual(decision.disposition,'proof_only_after_reexecution')
        self.assertFalse(decision.reusable_without_reexecution)
        self.assertNotIn('new',{record.source_id for record in after.evidence})

    def test_tampered_result_and_record_fail_binding(self):
        a,_,_=execute()
        for changes in ({'answer':'tampered'}, {'entailment_verified':True}, {'evidence':a.evidence[:2]}, {'calls':a.calls+1},
                        {'events':tuple(e for e in a.events if e.stage!='final_guard')},
                        {'evidence':(replace(a.evidence[0],text='tampered'),*a.evidence[1:])}):
            with self.subTest(changes=list(changes)),self.assertRaises(ValueError):
                replace(a,**changes)

    def test_invalid_dependency_closure_and_observation_binding(self):
        a,_,_=execute(); content=a.proof.content
        node=next(n for n in content.nodes if n.requirement_id=='join')
        bad=replace(node,resolution_keys=node.resolution_keys[:1])
        with self.assertRaisesRegex(ValueError,'dependency_not_closed'):
            replace(content,nodes=tuple(bad if n==node else n for n in content.nodes))
        with self.assertRaisesRegex(ValueError,'observation_binding'):
            replace(a.proof,validation=replace(a.proof.validation,validated_records_sha256=digest('forged')))

    def test_record_versions_bound_even_when_text_is_identical(self):
        a,_,_=execute()
        x=replace(item('x','uncited processing input'),metadata={'source_revision':'v2'})
        b,_,_=execute(initial=(item('a','event A'),item('b','event B'),x))
        self.assertEqual(compare_proven_results(a,b).disposition,'processing_changed')

    def test_final_guard_preserves_input_record_version_not_only_key(self):
        class DriftBackend(Backend):
            async def finalize(self,c,bundles,receipts,allowance):
                checked=await super().finalize(c,bundles,receipts,allowance)
                if len(self.guards)<2:return checked
                return replace(checked,bundles=tuple(bundle(replace(x,occurred_at=x.occurred_at.replace(day=11))
                    if x.id=='x' else x for x in b.relevant_memories) for b in checked.bundles))
        r,_,_=execute(backend_cls=DriftBackend)
        self.assertEqual(r.status,'partial')
        self.assertIn(r.reason,('final_guard_injected_evidence','processing_evidence_changed_before_delivery'))

    def test_time_and_cost_caps_preserved(self):
        c=contract(calls=4)
        r,_,_=execute(c)
        self.assertEqual(r.reason,'call_budget_exhausted')
        self.assertIs(type(r),ResearchResult)
        self.assertLessEqual(r.calls,c.limits.max_calls)
        self.assertEqual(r.model_call_reservations,0)


if __name__=='__main__':unittest.main()
