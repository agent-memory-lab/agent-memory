"""Reviewed joins over the ontology registry, store and native SQLite memory."""
import asyncio
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from agent_memory import AgentMemory, MemoryScope, SQLiteOntologyRegistry
from agent_memory.domain import MemoryQuery
from agent_memory.ontology.store import SQLiteOntologyStore
from agent_memory.retrieval.evidence_research import EvidenceResearchLoop, ResearchLimits
from agent_memory.retrieval.evidence_proof import ProvenResearchResult, validate_proven_result
from agent_memory.retrieval.evidence_research_contracts import digest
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


@pytest.mark.parametrize('mutation', [
    'none', 'alias-withdrawal', 'source-erasure', 'late-withdrawal',
    'late-ambiguity', 'late-erasure', 'stale-index', 'same-id-new-basis', 'shared-file', 'unavailable-guard',
    'wrapped', 'unguarded-wrapper', 'writer-race', 'writer-busy', 'late-generation', 'other-review',
    'memory-busy', 'schema-drift', 'restore-alias', 'other-scope', 'late-revision',
    'pre-reader-revision', 'unbound-sources',
])
@pytest.mark.parametrize('reader_model_calls', [0, 1])
def test_reviewed_identity_join_with_real_native_store_and_registry(tmp_path, mutation, reader_model_calls):
    async def run():
        scope=MemoryScope('v8-reviewed-join',user_id='alice',session_id='one')
        shared = mutation == 'shared-file'
        catalog = SQLiteOntologyRegistry(tmp_path / ('memory.db' if shared else 'registry.db'))
        store = SQLiteOntologyStore(tmp_path / ('memory.db' if shared else 'ontology.db'))
        await catalog.initialize()
        await catalog.register(scope,SCHEMA)
        await store.initialize()
        indexed = SCHEMA
        if mutation == 'schema-drift':
            indexed = replace(SCHEMA, classes=(
                replace(SCHEMA.classes[0], label='Product'), *SCHEMA.classes[1:],
            ))
        await store.register_schema(indexed)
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
            backend = SQLiteResearchBackend.from_memory(memory)
            review_backend = None if mutation == 'unbound-sources' else backend
            snap=await read_identity_snapshot(query,reqs,actor='host',ontology_id=SCHEMA.ontology_id,
                                               catalog=catalog,store=store,backend=review_backend)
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
            typed=ReviewedDayJoinReader(reviewed,witnesses,catalog=catalog,store=store,backend=review_backend)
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
            if mutation == 'other-review':
                plan = compile_reviewed_day_join(
                    snap, replace(reviewed.review, review_id='another'), limits=plan.contract.limits,
                ).plan
            graph=EvidenceRequirementGraph.for_contract(plan.contract, (
                (plan.relation_id, tuple(rid for rid, _ in plan.operands)),
            )) if reader_model_calls == 0 else None
            journal = []
            busy = []
            blocked = []

            def revise_source():
                with closing(sqlite3.connect(tmp_path / 'memory.db')) as writer, writer:
                    writer.execute(
                        "UPDATE events SET content=?, content_hash=? WHERE id=?",
                        ("New identity source", digest("New identity source"), other.event_id),
                    )

            if mutation == 'pre-reader-revision':
                revise_source()

            async def decision_sink(record):
                if record.action != 'research_delivery_candidate':
                    return
                if mutation == 'late-withdrawal':
                    await store.invalidate_sources(scope, (first.event_id,))
                elif mutation == 'late-ambiguity':
                    await store.upsert_projection(projection(
                        scope, identity='person:c', label='Chris', aliases=('alex-lab',),
                        source=other.event_id,
                    ))
                elif mutation == 'late-erasure':
                    await memory.forget(memory_ids=(second.event_id,), erase=True)
                elif mutation == 'stale-index':
                    # A competing Alex is part of the review, not the two day witnesses.
                    await memory.forget(memory_ids=(other.event_id,), erase=True)
                elif mutation == 'late-revision':
                    # Model a changed upstream revision with the same event ID.
                    revise_source()
                elif mutation == 'other-scope':
                    await store.upsert_projection(projection(
                        replace(scope, session_id='independent'), identity='person:a',
                        label='Alex', aliases=('alex-lab',), source='independent',
                    ))
                elif mutation in ('same-id-new-basis', 'restore-alias'):
                    await store.invalidate_sources(scope, (first.event_id,))
                    await store.upsert_projection(projection(
                        scope, identity='person:a', label='Alex', aliases=('alex-lab',),
                        source=first.event_id if mutation == 'restore-alias' else other.event_id,
                    ))
                elif mutation == 'late-generation':
                    updated = replace(SCHEMA, version='9.0.0')
                    await catalog.register(scope, updated)
                    await catalog.activate(
                        scope, SCHEMA.ontology_id, updated.version, expected_generation=1,
                        reason='new schema', authorizer=Approval(),
                    )
                    await catalog.rollback(
                        scope, SCHEMA.ontology_id, SCHEMA.version, expected_generation=2,
                        reason='return to original', authorizer=Approval(),
                    )
                elif mutation in ('writer-busy', 'memory-busy'):
                    path = 'ontology.db' if mutation == 'writer-busy' else 'memory.db'
                    busy.append(sqlite3.connect(tmp_path / path, timeout=0))
                    busy[0].execute('BEGIN IMMEDIATE')
                journal.append(record.action)

            async def wrapped(c, records, allowance):
                return await typed.resolve(c, records, allowance)

            if mutation == 'unavailable-guard':
                backend.finalize_reviewed = None
            options = {}
            if mutation == 'wrapped':
                options['identity_reader'] = typed
            loop = EvidenceResearchLoop(
                backend, reader, reader_model_calls=reader_model_calls, decision_sink=decision_sink,
                temporal_resolver=wrapped if 'wrap' in mutation else typed.resolve,
                requirement_graph=graph, proof_context_sha256=digest('host') if graph else None,
                **options,
            )
            files = (tmp_path / 'registry.db', tmp_path / 'ontology.db', tmp_path / 'memory.db')
            if mutation == 'writer-race':
                original = backend._check_snapshot

                def compete(*args):
                    if journal:
                        for path in files:
                            with closing(sqlite3.connect(path, timeout=0)) as competitor:
                                try:
                                    competitor.execute('BEGIN IMMEDIATE')
                                except sqlite3.OperationalError as error:
                                    assert error.sqlite_errorcode == sqlite3.SQLITE_BUSY
                                    blocked.append(path)
                    return original(*args)

                backend._check_snapshot = compete

            try:
                result = await loop.answer(plan.contract)
            finally:
                for connection in busy:
                    connection.close()
            if mutation in ('writer-race', 'writer-busy', 'memory-busy'):
                if mutation == 'writer-race':
                    assert blocked == list(files)
                for path in files:
                    with closing(sqlite3.connect(path, timeout=0)) as competitor:
                        competitor.execute('BEGIN IMMEDIATE')
            assert result.model_calls == 0 and not result.entailment_verified
            assert result.model_call_reservations == sum(reader_allowances)
            if mutation in ('unavailable-guard', 'unguarded-wrapper'):
                assert not reader_allowances and not journal
                assert result.reason == 'identity_guard_unavailable'
            elif mutation in ('schema-drift', 'pre-reader-revision', 'unbound-sources'):
                assert not reader_allowances and not journal
                assert result.reason == 'identity_changed_before_reader'
            elif mutation == 'other-review':
                assert not reader_allowances and not journal
                assert result.reason == 'identity_guard_mismatch'
            elif mutation in ('writer-busy', 'memory-busy'):
                assert journal == ['research_delivery_candidate']
                assert result.reason == 'callback_failed'
            elif mutation in ('none', 'shared-file', 'wrapped', 'writer-race', 'other-scope'):
                assert journal == ['research_delivery_candidate']
                assert result.status == 'answered'
                assert '2 calendar days (2024-02-28 to 2024-03-01)' in result.answer
                assert {first.event_id, second.event_id} <= {r.source_id for r in result.evidence}
                assert result.events[-2].stage == 'final_guard'
                if graph:
                    assert type(result) is ProvenResearchResult
                    validate_proven_result(result)
                return
            elif mutation == 'alias-withdrawal':
                assert reader_allowances and not journal
                assert result.reason == 'callback_failed'
            else:
                assert journal == ['research_delivery_candidate']
                if mutation in (
                    'late-withdrawal', 'late-ambiguity', 'late-generation',
                    'stale-index', 'same-id-new-basis', 'restore-alias', 'late-revision',
                ):
                    assert result.reason == 'identity_changed_before_delivery'
                else:
                    assert result.reason == 'evidence_changed_before_delivery'
            assert result.status == 'partial' and result.answer is None
            assert not result.evidence and not result.coverage_receipts
            assert not hasattr(result, 'proof')
            assert all(e.stage != 'delivery' for e in result.events)
    asyncio.run(run())
