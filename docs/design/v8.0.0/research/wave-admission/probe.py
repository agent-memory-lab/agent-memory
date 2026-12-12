"""Source-exact V8 wave-admission counterexamples and local overlay.
Run with the original research bundle extracted as argv[1]. No real DB/model.
"""
from pathlib import Path
import sys,json,difflib,hashlib, tempfile
from dataclasses import replace
root=Path(sys.argv[1]).resolve()
sys.path.insert(0,str(root))
import test_wave_budget as h
assert h.blob(h.POST/'evidence_research.py')=='cd8bf40535f0923a01250982866a17b1f7bb65b3'
source=(h.POST/'evidence_research.py').read_text()
old=source
# One minimum useful follow-up: search, input guard, reader, search,
# input guard, reader, final guard; planner adds a guard and a model reservation.
# Temporal resolution can run in both rounds. Conservative eligibility only;
# not a promise that arbitrary numbers of gaps or bytes fit the budget.
changes=[('def _reserve_waves(contract, backend):','def _reserve_waves(contract, backend, *, planner=False, temporal_resolver=False):'),('    query, limits = contract.query, contract.limits\n    return (','    query, limits = contract.query, contract.limits\n    temporal_calls = 2 if temporal_resolver and any(\n        r.kind == "temporal" for r in contract.requirements\n    ) else 0\n    return ('),('        and limits.max_rounds > 1\n','        and limits.max_rounds > 1\n        and limits.max_calls >= 7 + 2 * int(planner) + temporal_calls\n        and limits.max_model_calls >= 2 + int(planner)\n'),('budgeted = self.reserve_research_budget and _reserve_waves(contract, self.backend)','budgeted = self.reserve_research_budget and _reserve_waves(\n                contract, self.backend, planner=self.planner is not None,\n                temporal_resolver=self.temporal_resolver is not None,\n            )')]
for a,b in changes:
 assert source.count(a)==1,a
 source=source.replace(a,b)
path='src/agent_memory/retrieval/evidence_research.py'
patch='diff --git a/'+path+' b/'+path+'\n'+''.join(difflib.unified_diff(old.splitlines(True),source.splitlines(True),fromfile='a/'+path,tofile='b/'+path))
output=Path(sys.argv[2]);output.mkdir(parents=True,exist_ok=True)
(output/'wave_admission.patch').write_text(patch)
(output/'postimage.py').write_text(source)
with tempfile.TemporaryDirectory() as tmp:
 p=Path(tmp)/'overlay.py';p.write_text(source)
 fixed=h.load('agent_memory.retrieval.evidence_research_overlay',p)
 cases=[]
 for name,contract,initial,target in [
 ('call_budget_4',replace(h.query(),limits=replace(h.query().limits,max_calls=4)),[h.item('A'),h.item('X'),h.item('B')],{'B':[h.item('B')]}),
 ('model_reservation_1',replace(h.query(),limits=replace(h.query().limits,max_model_calls=1)),[h.item('A'),h.item('X'),h.item('B')],{'B':[h.item('B')]}),
 ('duplicate_target',h.query(),[h.item('A'),h.item('X'),h.item('B')],{'B':[h.item('A'),h.item('X')]}),
 ('long_evidence',h.query(),[h.item('A'),h.item('B',192)],{'B':[h.item('B',192)]}),
 ('prior_repair',h.query(),None,None),
 ]:
  arms={}
  for arm,mod in [('legacy',h.OLD),('v8',h.NEW),('overlay',fixed)]:
   b=h.Backend(initial=initial,targeted=target)
   opts={} if arm=='legacy' else {'reserve_research_budget':True}
   r=h.asyncio.run(mod.EvidenceResearchLoop(b,b.reader,**opts).answer(contract))
   arms[arm]={'status':r.status,'reason':r.reason,'calls':r.calls,'model_calls':r.model_calls,'model_call_reservations':r.model_call_reservations,'reserved_units':r.reserved_tokens,'search_caps':[x[:3] for x in b.searches]}
  expected={'call_budget_4':('answered','partial','answered'),'model_reservation_1':('answered','partial','answered'),'duplicate_target':('answered','partial','partial'),'long_evidence':('answered','answered','answered'),'prior_repair':('partial','answered','answered')}[name]
  assert tuple(x['status'] for x in arms.values())==expected,(name,arms)
  b=h.Backend(initial=initial,targeted=target)
  r=h.asyncio.run(fixed.EvidenceResearchLoop(b,b.reader).answer(contract))
  assert (r.status,r.reason,r.calls,r.model_call_reservations,[x[:3] for x in b.searches]) == tuple(arms['legacy'][k] for k in ('status','reason','calls','model_call_reservations','search_caps'))
  cases.append({'case':name,'arms':arms,'default_matches_legacy':True})
 # Check static floor including additional planner/temporal calls and existing default path.
 c=h.query(); b=h.Backend()
 for planner in (False,True):
  for temporal in (False,True):
   v=replace(c,requirements=(c.requirements[0],h.C.EvidenceRequirement('B','second',kind='temporal',precision='day')) if temporal else c.requirements)
   min_calls=7+2*planner+2*temporal
   for calls in range(4,12):
    for reservations in range(1,4):
     w=replace(v,limits=replace(v.limits,max_calls=calls,max_model_calls=reservations))
     assert fixed._reserve_waves(w,b,planner=planner,temporal_resolver=temporal)==(calls>=min_calls and reservations>=2+planner)
 # Default remains original on all five input cases; patch only gates enabled policy.
 print('5 paired source-exact cases and 96 eligibility combinations passed.')
report={'base':'db7ea6f5eeb4329ae65333cc1474fc37f0abdc10','source_blob':'cd8bf40535f0923a01250982866a17b1f7bb65b3','experiment':'exact loop and contracts with deterministic doubles; not real QA/SQLite/PG/CI','cases':cases,'eligibility_combinations':96,'limitations':['duplicate-target regression remains','time and transport reservations not guaranteed; arbitrary gap counts can exceed minimum','no real retrieval/guard/benchmark','overlay not uploaded'],'new_paid_model_calls':0,'api_cost_usd':0}
(output/'result.json').write_text(json.dumps(report,indent=2)+'\n')
