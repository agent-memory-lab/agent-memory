"""Reproduce the exact-source research overlay; no network or model calls."""
from pathlib import Path
import hashlib, json, sys, difflib, tempfile, shutil, subprocess, zipfile
from dataclasses import replace
from itertools import product

ROOT=Path(__file__).resolve().parent
UPSTREAM=ROOT/'inputs'/'wave_admission.zip'
EXPECTED_SHA='1d2a9e05e5b52bd1ace8f5f473cc1fc7dc6c8bfb90370278f6b1860462e0dd67'
def sha(data): return hashlib.sha256(data).hexdigest()
def blob(data): return hashlib.sha1(f'blob {len(data)}\0'.encode()+data).hexdigest()
with tempfile.TemporaryDirectory() as d:
    work=Path(d)
    with zipfile.ZipFile(UPSTREAM) as z:
        assert z.testzip() is None
        prior=z.read('postimage.py')
        original=z.read('original_v8_research.zip')
    assert sha(prior)==EXPECTED_SHA
    assert sha(original)=='fc606c7ce37bd7e66fbffc41caf0d34a84d3603062da7ba1da937b352114d12d'
    with zipfile.ZipFile(__import__('io').BytesIO(original)) as z:
        assert z.testzip() is None
        z.extractall(work/'original')
    sys.path.insert(0,str(work/'original'))
    import test_wave_budget as h
    assert h.blob(h.POST/'evidence_research.py')=='cd8bf40535f0923a01250982866a17b1f7bb65b3'
    source=prior.decode()
    def substitute(a,b):
        global source
        assert source.count(a)==1, a
        source=source.replace(a,b)
    substitute('class EvidenceResearchLoop:\n', '''def _can_recover_wave(session, records, round_index):
    """Admission for one append-only retry of the original open fact query.

    These are lower bounds on work still required, not a promise that a
    reader of the expanded evidence will fit the transport/time budget.
    Session.call and the normal aggregate and delivery guards remain binding.
    """
    contract = session.contract
    limits = contract.limits
    # Search + input guard + reader + final guard, and two optional journal
    # calls. No new planner/temporal call is needed for a successful fact retry.
    minimum_calls = 4 + 2 * int(session.sink is not None)
    minimum_transport = (
        len(canonical_json((contract.fingerprint, contract.query.text)).encode())
        + contract.query.token_budget + limits.reader_output_tokens
    )
    return (
        all(req.kind == "fact" for req in contract.requirements)
        and round_index + 1 < limits.max_rounds
        and session.calls + minimum_calls <= limits.max_calls
        and session.models + 1 <= limits.max_model_calls
        and session.tokens + minimum_transport <= limits.max_reserved_tokens
        and len(records) < limits.max_evidence_items
        and sum(token_estimate(r.text) for r in records) < contract.query.token_budget
    )


class EvidenceResearchLoop:
''')
    substitute('''            attempted = set()
            for round_index in range(contract.limits.max_rounds):
                before''','''            attempted = set()
            recovery_used = False
            recovery_pending = False
            for round_index in range(contract.limits.max_rounds):
                recovering = recovery_pending
                recovery_pending = False
                before''')
    substitute('''                    if budgeted:
                        search_contract = _wave_contract(''','''                    if budgeted and recovering:
                        # Use the original query and full original cap exactly
                        # once. The unique union must still fit the global cap;
                        # never drop previously observed inputs to make room.
                        session.events.append(ResearchEvent(
                            "wave_recovery", "original_query_full_cap"
                        ))
                    elif budgeted:
                        search_contract = _wave_contract(''')
    substitute('''                    raise _Stop("no_new_evidence")
                await session.record("evidence", "acquired", records)''','''                    if budgeted and not recovery_used and _can_recover_wave(
                        session, records, round_index
                    ):
                        recovery_used = True
                        recovery_pending = True
                        pending = (None,)
                        session.events.append(ResearchEvent(
                            "wave_recovery", "scheduled_after_no_progress"
                        ))
                        continue
                    raise _Stop("no_new_evidence")
                await session.record("evidence", "acquired", records)''')
    path='src/agent_memory/retrieval/evidence_research.py'
    new=source.encode()
    (ROOT/'postimage.py').write_bytes(new)
    (ROOT/'wave_recovery.patch').write_text('diff --git a/'+path+' b/'+path+'\n'+''.join(difflib.unified_diff(prior.decode().splitlines(True),source.splitlines(True),fromfile='a/'+path,tofile='b/'+path)))
    target=work/'apply'/path; target.parent.mkdir(parents=True);target.write_bytes(prior)
    subprocess.run(['git','apply','--check',str(ROOT/'wave_recovery.patch')],cwd=work/'apply',check=True)
    subprocess.run(['git','apply',str(ROOT/'wave_recovery.patch')],cwd=work/'apply',check=True)
    assert target.read_bytes()==new
    compile(source,'postimage.py','exec')
    (work/'prior.py').write_bytes(prior)
    A=h.load('agent_memory.retrieval.admission_research',work/'prior.py')
    R=h.load('agent_memory.retrieval.recovery_research',ROOT/'postimage.py')
    cases=[]
    def run(mod,c,b,enabled=True,**kwargs):
        opts={} if mod is h.OLD else {'reserve_research_budget':enabled}
        return h.asyncio.run(mod.EvidenceResearchLoop(b,b.reader,**opts,**kwargs).answer(c))
    def metrics(r,b):
        return dict(status=r.status,reason=r.reason,calls=r.calls,model_calls=r.model_calls,
            reservations=r.model_call_reservations,transport_reserved_units=r.reserved_tokens,
            evidence_items=len(r.evidence),content_estimate=sum(h.token_estimate(x.text) for x in r.evidence),
            search_caps=[list(x[:3]) for x in b.searches],
            recovery_events=[e.outcome for e in r.events if e.stage=='wave_recovery'] if hasattr(r.events[0] if r.events else None,'stage') else [e.outcome for e in r.events if getattr(e,'action',None)=='wave_recovery'])
    def scenario(name,c,make,expected,expected_searches=None,reason=None):
        row={}
        for label,mod in [('legacy',h.OLD),('v8_admission',A),('v8_recovery',R)]:
            b=make();r=run(mod,c,b)
            row[label]=metrics(r,b)
            if r.status=='answered':
                assert len(r.evidence)<=c.limits.max_evidence_items
                assert sum(h.token_estimate(x.text) for x in r.evidence)<=c.query.token_budget
                assert all(fp==c.fingerprint for fp in b.guard_fingerprints)
            else:
                assert r.answer is None and r.evidence==()
            assert r.calls<=c.limits.max_calls and r.model_call_reservations<=c.limits.max_model_calls
            assert r.reserved_tokens<=c.limits.max_reserved_tokens
        assert tuple(r['status'] for r in row.values())==expected,(name,row)
        if expected_searches is not None:
            assert len(row['v8_recovery']['search_caps'])==expected_searches,(name,row)
        if reason: assert row['v8_recovery']['reason']==reason,(name,row)
        b=make();r=run(R,c,b,enabled=False)
        assert metrics(r,b)==row['legacy'],(name,'default changed',metrics(r,b),row['legacy'])
        cases.append({'case':name,'arms':row,'default_matches_legacy':True})
    c=h.query()
    def dup(): return h.Backend(initial=[h.item('A'),h.item('X'),h.item('B')],targeted={'B':[h.item('A'),h.item('X')]})
    scenario('duplicate_target',c,dup,('answered','partial','answered'),3)
    scenario('empty_target',c,lambda: h.Backend(initial=[h.item('A'),h.item('X'),h.item('B')],targeted={'B':[]}),('answered','partial','answered'),3)
    scenario('no_progress_after_recovery',c,lambda: h.Backend(initial=[h.item('A'),h.item('X')],targeted={'B':[h.item('A')]}),('partial','partial','partial'),3,'no_new_evidence')
    scenario('call_cap_7',replace(c,limits=replace(c.limits,max_calls=7)),dup,('answered','partial','partial'),2,'no_new_evidence')
    scenario('only_two_rounds',replace(c,limits=replace(c.limits,max_rounds=2)),dup,('answered','partial','partial'),2,'no_new_evidence')
    scenario('model_cap_1',replace(c,limits=replace(c.limits,max_model_calls=1)),dup,('answered','answered','answered'),1)
    scenario('normal_target_success',c,lambda: h.Backend(),('partial','answered','answered'),2)
    scenario('full_first_search_suffices',c,lambda: h.Backend(initial=[h.item('A'),h.item('B')]),('answered','answered','answered'),1)
    class ChangedPool(h.Backend):
        async def search(self,co,req,route,allowance):
            if req is None and self.searches:
                self.initial=[h.item('C'),h.item('D'),h.item('B')]
            return await super().search(co,req,route,allowance)
    scenario('changed_pool_union_over_cap',c,lambda: ChangedPool(initial=[h.item('A'),h.item('X')],targeted={'B':[h.item('A')]}),('partial','partial','partial'),3,'evidence_budget_exhausted')
    class Revoke(h.Backend):
        async def search(self,co,req,route,allowance):
            if req is None and self.searches: self.revoked.add('A')
            return await super().search(co,req,route,allowance)
    scenario('revoked_during_recovery',c,lambda: Revoke(initial=[h.item('A'),h.item('X'),h.item('B')],targeted={'B':[h.item('A')]}),('answered','partial','partial'),3,'evidence_changed_before_reader')
    class RevokeAfterRead(h.Backend):
        async def reader(self,co,records,allowance):
            r=await super().reader(co,records,allowance)
            if len(self.searches)==3:self.revoked.add('B')
            return r
    scenario('revoked_before_final_delivery',c,lambda: RevokeAfterRead(initial=[h.item('A'),h.item('X'),h.item('B')],targeted={'B':[h.item('A')]}),('answered','partial','partial'),3,'evidence_changed_before_delivery')
    # Admission combinations, independent expectation computed directly from
    # remaining resources (facts, non-exhausted context, 3 total rounds).
    n=0
    for calls,models,round_index,journal,transport in product(range(4,9),range(1,4),range(1,3),[False,True],[False,True]):
        session=R._Session(c, object() if journal else None)
        session.calls=c.limits.max_calls-calls
        session.models=c.limits.max_model_calls-models
        session.tokens=0 if transport else c.limits.max_reserved_tokens
        expect=calls>=(6 if journal else 4) and round_index==1 and transport
        assert R._can_recover_wave(session,(),round_index)==expect
        n+=1
    result={'base_main':'87154e98511c06a38b223b85f53365e6633f0983','pr_head':'db7ea6f5eeb4329ae65333cc1474fc37f0abdc10','pr_source_blob':'cd8bf40535f0923a01250982866a17b1f7bb65b3','prior_postimage_sha256':sha(prior),'new_postimage_sha256':sha(new),'new_postimage_git_blob':blob(new),'upstream_archive_sha256':sha(UPSTREAM.read_bytes()),'experiment':'actual source loop and contract with deterministic backend/domain/reader/guard doubles; not actual QA or native integration','cases':cases,'admission_checks':n,'paid_model_calls':0,'paid_api_cost_usd':0,'real_QA':None,'real_recall':None,'real_full_turn':None,'real_p50_ms':None,'real_p95_ms':None,'limitations':['full-cap retry may return incompatible new windows; union is checked, no eviction','additional round, calls and conservative byte reservation; not calibrated','only open native fact queries; no temporal recovery','no actual database or raw dataset; no end-to-end score','no GitHub writes or workflow triggers']}
    (ROOT/'result.json').write_text(json.dumps(result,indent=2)+'\n')
    print(f'{len(cases)} paired cases and {n} resource admission checks passed; exact preimage patch apply verified.')
    print('postimage SHA256',sha(new))
