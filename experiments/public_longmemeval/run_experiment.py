"""Real LongMemEval development diagnostic. The user runs authenticated calls."""
from __future__ import annotations

if __package__ in (None, ""):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import argparse, asyncio, getpass, hashlib, json, sqlite3, sys, time, warnings
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from experiments.public_longmemeval.core import core_identity, input_identity
from experiments.public_longmemeval.extraction import SOURCE_BOUND_VERSION, ClaimGenerator, chunks
from experiments.public_longmemeval.reader_context import (
    CORE_TOKEN_BUDGET, CORE_ITEM_LIMIT, LEGACY_CONTEXT_BYTES, ReaderContextError,
    core_reader_context, legacy_reader_context, legacy_pack, reader_contract,
    source_labeled_context, answer_with_sources, answer_with_checks, equal_evidence_context,
    equal_budget_raw_chunks, EQUAL_RAW_CHUNK_TOKENS,
)
from experiments.public_longmemeval.public_retrieval import REPO_REVISION, sha, blind_sessions, BlindSession, bm25

ROOT = Path(__file__).resolve().parent
ARMS = ('no-memory', 'bm25-raw-chunk', 'recent-raw-chunk', 'agent-memory')
CONTEXT_BYTES = LEGACY_CONTEXT_BYTES  # Legacy raw-baseline cap only.

def verify(reader_version='v2', packing_version='v2', *, source_bound_claims=False, evidence_budget_mode='legacy'):
    if sys.version_info < (3,13):
        raise RuntimeError('Requires installed Python 3.13+; nothing is installed automatically')
    if any(not (ROOT/"smoke"/name).is_file() for name in ("corpus.json", "query.json", "gold.evaluator-only.json")):
        raise RuntimeError("Optional sample is absent; run download_full and prepare_smoke explicitly first")
    if evidence_budget_mode not in ('legacy', 'equal-estimated'):
        raise ValueError('Unknown evidence budget mode')
    contract = reader_contract(reader_version)
    if evidence_budget_mode == 'equal-estimated':
        contract['raw-baselines'] = {'mode': 'raw-whole-evidence/v1',
            'budget_owner': 'raw_ranked_whole_item_packer',
            'evidence_estimated_token_budget': CORE_TOKEN_BUDGET,
            'item_limit': CORE_ITEM_LIMIT, 'partial_final_item_allowed': False,
            'raw_chunk_estimated_token_cap': EQUAL_RAW_CHUNK_TOKENS,
            'raw_chunk_policy': 'contiguous_character_windows_with_date_prefix_before_ranking'}
        if reader_version in ('v3', 'v4'):
            contract['raw-baselines']['source_framing'] = 'applied after whole-item text selection'
        contract['shared_estimated_evidence_cap'] = True
        contract['comparison_note'] = ('Shared estimated evidence-content cap and item limit; '
            'selection algorithms, framing, and actual model tokens may differ.')
    identity=core_identity()
    from agent_memory.retrieval.packing_policy import packing_contract
    packing = packing_contract(packing_version)
    inputs=input_identity(ROOT/"smoke")
    manifest=json.loads((ROOT/'smoke/manifest.json').read_text(encoding='utf-8'))
    for name,digest in manifest['artifacts'].items():
        if sha(ROOT/'smoke'/name)!=digest: raise ValueError('Dataset artifact integrity check failed')
    record=json.loads((ROOT/'smoke/corpus.json').read_text(encoding='utf-8'))
    query=json.loads((ROOT/'smoke/query.json').read_text(encoding='utf-8'))
    blind_sessions(record)
    if set(query)!={'case_id','question','question_date'} or query['case_id']!=record['case_id']:
        raise ValueError('Unexpected query fields')
    parts=sum(len(list(chunks('\n'.join(t['role']+': '+t['content'] for t in s['turns'])))) for s in record['sessions'])
    answer_calls = 8 if reader_version == 'v4' else 4
    return record,query,{'sessions':len(record['sessions']),'turns':sum(len(s['turns']) for s in record['sessions']),
                        'extraction_calls':parts,'answer_calls':answer_calls,'max_calls_needed':parts+answer_calls,'core_identity':identity,'input_artifacts':inputs,
                        'dataset_revision':manifest['dataset_revision'],'reader_contract':contract, 'evidence_budget_mode':evidence_budget_mode,
                        'packing_contract':packing,'source_bound_claims':source_bound_claims,
                        'extraction_version':SOURCE_BOUND_VERSION if source_bound_claims else 'trajectory-claims-v1'}

def pack(memories):
    """Compatibility alias for the legacy raw baseline; native delivery uses v2."""
    return legacy_pack(memories)

async def experiment(client, output, *, reader_version='v2', packing_version='v2', source_bound_claims=False, evidence_budget_mode='legacy'):
    from experiments.public_longmemeval.transport import atomic_write_json
    record,query,plan=verify(reader_version, packing_version, source_bound_claims=source_bound_claims,
        evidence_budget_mode=evidence_budget_mode)
    output.mkdir(parents=True,exist_ok=False)
    from agent_memory import MemoryScope
    from agent_memory.capture.policy import CaptureSanitizer
    from agent_memory.composition import build_local_kernel
    from agent_memory.evaluation.comparison import AgentMemoryComparisonAdapter, RawInteraction
    from agent_memory.providers import GeneratedTrajectoryClaimExtractor
    from agent_memory.unified_memory import SQLiteDeletionJournal, UnifiedMemory
    database=output/'agent-memory.sqlite3'; generator=ClaimGenerator(client, source_bound=source_bound_claims)
    memory=UnifiedMemory(build_local_kernel(database,packing_version=packing_version,extractor=GeneratedTrajectoryClaimExtractor(generator,
        provider='openai-compatible-user-selected',model=client.model,
        event_types=('user.message','agent.model.completed','agent.tool.completed'),fail_open=False,
        require_source_quote=source_bound_claims, prompt_version=plan['extraction_version'])),
        MemoryScope('public-longmemeval-real',user_id=record['case_id'],session_id='one-question'),
        journal=SQLiteDeletionJournal(str(database)+'.deletions.db'),sanitizer=CaptureSanitizer(redact_builtin=False))
    result={'status':'running','evidence_class':'real_public_dataset_user_run','official_score_equivalent':False,
      'case_id':query['case_id'],'question':query['question'],'question_date':query['question_date'],
      'input_artifacts':plan['input_artifacts'],'protocol':plan,'runner_sha256':sha(Path(__file__)),'model':client.model,'embedding_mode':'default-no-embedding',
      'core_recall_estimated_token_budget':CORE_TOKEN_BUDGET,'arms':{},'events_completed':0,'extraction_seconds':None,'provider_event_source_map':{},'provider_event_metadata':{},
      'extraction_rejections':{},'extraction_claims_accepted':0,
      'purpose':'Single selected development case diagnostic; not a representative accuracy estimate'}
    start=time.monotonic(); initialized=False
    def checkpoint():
        result['seconds']=time.monotonic()-start
        result['model_calls']=len(client.receipts)
        result['receipts']=client.receipts
        if hasattr(client,'budget_summary'):
            result['cumulative_budget']=client.budget_summary()
        atomic_write_json(output/'result.json',result)
    async def answer(name, reader_input, retrieval_seconds):
        if reader_version in ('v3', 'v4') and not reader_input.diagnostics['mode'].endswith('/v3'):
            reader_input = source_labeled_context(reader_input)
        context=reader_input.context
        result['arms'][name]={'status':'answering','retrieved_candidates':reader_input.candidates,
          'delivered_memories':reader_input.delivered, 'reader_delivery':reader_input.diagnostics,
          'reader_context':context,'context_utf8_bytes':len(context.encode()),'retrieval_seconds':retrieval_seconds}
        checkpoint(); started=time.monotonic()
        if reader_version == 'v4':
            evaluated = await answer_with_checks(client, reader_input=reader_input,
                question=query['question'], question_date=query['question_date'], phase='answer:'+name)
            result['arms'][name]['answer_reader'] = evaluated
            checkpoint()
            if evaluated['status'] == 'invalid':
                raise ReaderContextError('invalid_v4_reader_response')
            answer = evaluated['answer']
        elif reader_version == 'v3':
            from examples.memory_evidence_reader import render_answer
            raw, evaluated = await answer_with_sources(client, reader_input=reader_input,
                question=query['question'], question_date=query['question_date'], phase='answer:'+name)
            result['arms'][name].update(answer_reader_raw=raw, answer_reader=evaluated.to_dict())
            checkpoint()
            answer = render_answer(evaluated)
        else:
            answer=await client.chat('Answer the question using only the retrieved memory. Do not use outside knowledge. '
              'If the memory does not provide enough information, say you do not know. Answer concisely.\n'
              f"Question date: {query['question_date']}\nQuestion: {query['question']}\nRetrieved memory:\n{context}",
              'answer:'+name,limit=384)
        result['arms'][name].update(status='completed',hypothesis=answer,answer_seconds=time.monotonic()-started)
        checkpoint()
    try:
        def raw_chunks(session):
            text = '\n'.join(t['role']+': '+t['content'] for t in session['turns'])
            prefix = '['+session['occurred_at']+'] '
            if evidence_budget_mode == 'equal-estimated':
                yield from equal_budget_raw_chunks(text, prefix=prefix)
            else:
                for part in chunks(text):
                    yield prefix + part
        raw=[BlindSession(s['source_id']+f'-part-{i:03d}',s['occurred_at'],c)
          for s in record['sessions'] for i,c in enumerate(raw_chunks(s))]
        byid={x.source_id:x for x in raw}
        sessions = {s['source_id']: s for s in record['sessions']}
        def item(x):
            sid = x.source_id.rsplit('-part-', 1)[0]
            return {'id':x.source_id,'text':x.text,'source_ids':[sid], 'kind':'event',
                'source_details':[{'source_id':sid,'occurred_at':x.occurred_at,
                    'roles':sorted({t['role'] for t in sessions[sid]['turns']}), 'speaker_scope':'mixed_transcript'}]}
        raw_context = equal_evidence_context if evidence_budget_mode == 'equal-estimated' else legacy_reader_context
        await answer('no-memory',raw_context([]),0)
        started=time.monotonic();ranked=bm25(query['question'],raw,8)
        await answer('bm25-raw-chunk',raw_context([item(byid[k]) for k in ranked]),time.monotonic()-started)
        started=time.monotonic();recent=sorted(raw,key=lambda x:(x.occurred_at,x.source_id),reverse=True)[:8]
        await answer('recent-raw-chunk',raw_context([item(x) for x in recent]),time.monotonic()-started)
        await memory.initialize();initialized=True; adapter=AgentMemoryComparisonAdapter(memory);started=time.monotonic()
        for s in record['sessions']:
            for i,c in enumerate(chunks('\n'.join(t['role']+': '+t['content'] for t in s['turns']))):
                capture=await adapter.add(RawInteraction(s['source_id']+f'-part-{i:03d}','user',c,datetime.fromisoformat(s['occurred_at'])))
                if not capture.provider_event_id: raise RuntimeError('Core returned no provider event identifier')
                if capture.extraction is None:
                    raise RuntimeError('Missing extraction diagnostic')
                result['extraction_claims_accepted'] += capture.extraction.accepted_count
                reasons = result['extraction_rejections']
                for rejection in capture.extraction.rejections:
                    reasons[rejection.reason] = reasons.get(rejection.reason, 0) + rejection.count
                result['provider_event_source_map'][capture.provider_event_id]=s['source_id']
                result['provider_event_metadata'][capture.provider_event_id] = {
                    'source_id':s['source_id'], 'occurred_at':s['occurred_at'],
                    'roles':sorted({t['role'] for t in s['turns']})}
                result['events_completed']+=1;checkpoint()
                print('Saved memory segment',result['events_completed'],'/',plan['extraction_calls'],flush=True)
        result['extraction_seconds']=time.monotonic()-started
        result['extraction_claims_proposed']=generator.proposed
        result['extraction_claims_meeting_confidence_threshold']=generator.meeting_confidence_threshold
        with closing(sqlite3.connect(database)) as conn:
            result['persisted_claims']=conn.execute('SELECT COUNT(*) FROM claims').fetchone()[0]
        if not result['persisted_claims']: raise RuntimeError('No facts persisted; write path is not validated')
        started=time.monotonic()
        # Structured readers can carry dated state and source records together.
        # The explicit experimental packing versions retain their configured policy.
        structured_state = reader_version in ('v3', 'v4') and packing_version == 'v2'
        budget = None
        if structured_state:
            from agent_memory.retrieval.lossless_packing import LosslessBudget
            from agent_memory.retrieval.packing import token_estimate

            def evidence_cost(state, items):
                if len(state) + len(items) > CORE_ITEM_LIMIT:
                    return CORE_TOKEN_BUDGET + 1
                return sum(token_estimate(item.text) for item in (*state, *items))

            budget = LosslessBudget(evidence_cost, 'public-reader-content-and-item-limit')
        bundle=await memory.recall(query['question'],limit=CORE_ITEM_LIMIT,
          token_budget=CORE_TOKEN_BUDGET,include_current_state=structured_state,reader_budget=budget)
        reader_input=core_reader_context(bundle,result['provider_event_source_map'],
          token_budget=CORE_TOKEN_BUDGET,item_limit=CORE_ITEM_LIMIT,version=reader_version,
          source_metadata=result['provider_event_metadata'])
        await answer('agent-memory',reader_input,time.monotonic()-started)
        result['status']='completed';result['answer_accuracy']=None
    except BaseException as e:
        result['status']='incomplete';result['error_type']=type(e).__name__
        if isinstance(e, ReaderContextError): result['reader_contract_error']=str(e)
        raise
    finally:
        try:
            if initialized: await memory.close()
        except Exception as e:
            result['status']='incomplete'
            result['cleanup_error_type']=type(e).__name__
            raise
        finally:
            checkpoint()
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('command',choices=['preflight','run'])
    p.add_argument('--config',type=Path,default=ROOT/'config.local.json')
    p.add_argument('--reader-version', choices=('v2','v3','v4'), default='v3',
                   help='v3 default; opt-in v4 adds an accounted support audit; v2 preserves legacy answering')
    p.add_argument('--packing-version', choices=('v2','v3','v4','v5'), default='v2',
                   help='v2 is stable; experimental v3/v4/v5 are independent of the reader version')
    p.add_argument('--source-bound-claims', action=argparse.BooleanOptionalAction, default=True,
                   help='require verbatim evidence and asserted modality before publishing extracted state')
    p.add_argument('--evidence-budget-mode', choices=('legacy','equal-estimated'), default='legacy',
                   help='Match estimated evidence cap and item limit without truncating raw items')
    args=p.parse_args();_,_,plan=verify(args.reader_version, args.packing_version, source_bound_claims=args.source_bound_claims,
        evidence_budget_mode=args.evidence_budget_mode)
    print(json.dumps(plan,ensure_ascii=False,indent=2))
    if args.command=='preflight': return
    from experiments.public_longmemeval.transport import Config, Client, prompt_api_key
    if not args.config.is_file():
        print('Copy config.example.json to config.local.json and fill your endpoint and verified tariff first.',file=sys.stderr)
        raise SystemExit(1)
    config=Config(**json.loads(args.config.read_text(encoding='utf-8')))
    if config.max_calls<plan['max_calls_needed']: raise ValueError('Configured call cap is too small for full history')
    print('Public corpus and prompts will be sent to your configured provider. No gold answer is sent.')
    print('Keep state/ in this folder across every run. Never delete/copy it to reset accounting.')
    if input('Type RUN REAL PUBLIC EXPERIMENT to proceed: ').strip()!='RUN REAL PUBLIC EXPERIMENT': return
    key=prompt_api_key()
    if not key: raise ValueError('No key supplied')
    with Client(config,key,ROOT/'state') as client:
        client.accept_budget()
        asyncio.run(experiment(client,ROOT/'runs'/('run-'+datetime.now().strftime('%Y%m%d-%H%M%S')),
            reader_version=args.reader_version, packing_version=args.packing_version, source_bound_claims=args.source_bound_claims,
            evidence_budget_mode=args.evidence_budget_mode))
    print('Saved answers and receipts. Run evaluate.py on the saved run directory for independent manual review.')
if __name__=='__main__':
    try: main()
    except Exception as e:
        from experiments.public_longmemeval.transport import TransportError
        if isinstance(e,TransportError): print(str(e),file=sys.stderr)
        print('Stopped safely:',type(e).__name__,'Inspect persisted result and state; do not retry unresolved requests.',file=sys.stderr)
        raise SystemExit(1)
