"""Paired case bootstrap on existing frozen development artifacts, not holdout."""
import json, zipfile, hashlib, random, math, sys
from collections import defaultdict
from pathlib import Path

def load(path):
    raw=Path(path).read_bytes()
    with zipfile.ZipFile(path) as z:
        ranking=z.read('rankings.json'); s=json.loads(z.read('summary.json')); r=json.loads(ranking)
    assert hashlib.sha256(ranking).hexdigest()==s['results_sha256']
    assert len(r['rows'])==100 and r['split']=='development' and r['cases']==50
    return {'sha256':hashlib.sha256(raw).hexdigest(),'identity':r['core_identity'],'manifest':r['prepared_manifest_sha256'],'dataset':r['dataset_sha256'],'cases':{c['case_id']:c for c in s['answer_turn_diagnostic']['per_case']},'rows':r['rows']}

def compare(a,b,seed=42,n=20000):
    d=[y-x for x,y in zip(a,b,strict=True)]; rng=random.Random(seed); m=len(d)
    v=sorted(sum(d[rng.randrange(m)] for _ in range(m))/m for _ in range(n))
    return {'n':m,'delta_pp':100*sum(d)/m,'bootstrap_95_percentile_pp':[100*v[int(.025*n)],100*v[int(.975*n)-1]],'wins':sum(x>1e-12 for x in d),'losses':sum(x< -1e-12 for x in d),'ties':sum(abs(x)<=1e-12 for x in d)}

def main(rawfile,alignedfile,out):
    a,b=load(rawfile),load(alignedfile)
    assert a['manifest']==b['manifest'] and a['dataset']==b['dataset'] and a['identity']['files']==b['identity']['files']
    assert set(a['cases'])==set(b['cases']) and len(a['cases'])==44
    ids=sorted(a['cases']); arms=('bm25-window','native-default-no-model')
    metrics=('labelled_turn_full_fraction','labelled_turn_any_fraction','all_labelled_turns_full')
    def vals(x,arm,m): return [x['cases'][i]['arms'][arm][m] for i in ids]
    comparisons={}
    for arm in arms:
        comparisons[arm+'_aligned_vs_raw']={m:compare(vals(a,arm,m),vals(b,arm,m)) for m in metrics}
    comparisons['aligned_native_vs_bm25']={m:compare(vals(b,arms[0],m),vals(b,arms[1],m)) for m in metrics}
    missing=defaultdict(lambda:{'cases':0,'labels':0,'missing_full_turns':0,'unhit_turns':0,'missing_case_macro_mass':0.0})
    for cid in ids:
        row=b['cases'][cid]; x=row['arms'][arms[1]]; n=x['labelled_turns']; k=missing[row['question_type']];k['cases']+=1;k['labels']+=n;k['missing_full_turns']+=round(n*(1-x['labelled_turn_full_fraction']));k['unhit_turns']+=round(n*(1-x['labelled_turn_any_fraction']));k['missing_case_macro_mass']+=1-x['labelled_turn_full_fraction']
    result={'raw_zip_sha256':a['sha256'],'aligned_zip_sha256':b['sha256'],'raw_commit':a['identity']['git_revision'],'aligned_commit':b['identity']['git_revision'],'dataset_sha256':b['dataset'],'seed':42,'replicates':20000,'comparisons':comparisons,'aligned_native_missing_by_type':dict(missing),'limitation':'Exploratory paired case resampling, not independent holdout evidence or corrected inference after adaptive development selection. No QA scores; no model inference.'}
    Path(out).write_text(json.dumps(result,indent=2)+'\n'); print(json.dumps(result,indent=2))
if __name__=='__main__': main(*sys.argv[1:])
