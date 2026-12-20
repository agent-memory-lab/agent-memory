"""Fixed evidence extractive QA diagnostic; not a production Reader or semantic judge."""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
from time import perf_counter
from . import development_retrieval as dev
from . import v8_asof_reader_capacity as base
from . import v8_gold_turn_reader as gold
from . import v8_full_turn_priority as packing
from . import v8_flan_size_probe as previous
from .public_retrieval import DATASET_SHA256, sha

MODEL = "deepset/roberta-base-squad2"
REV_PREFIX = "e09df91"
WEIGHT = "ac5db66fdcfecb400345d09787b71009d60805ef9883451071669cf951b5e2c7"
SCHEMA = "v8-fixed-evidence-extractive/1"
ARMS = previous.ARMS

def context(pieces):
    # Timestamps are metadata, not permissible answer spans.
    chunks, ranges, n = [], [], 0
    for when, value in pieces:
        prefix = "[" + when + "] "
        chunks.append(prefix + value + "\n")
        ranges.append((n+len(prefix), n+len(prefix)+len(value)))
        n += len(chunks[-1])
    return "".join(chunks), ranges

def best_span(starts, ends, offsets, seq, ranges, cls):
    """No truncation, no question/timestamp/cross-source answer, no tuned threshold."""
    if not len(starts)==len(ends)==len(offsets)==len(seq):
        raise ValueError("span shape drift")
    if any(not math.isfinite(float(x)) for x in (*starts,*ends)):
        raise ValueError("nonfinite logits")
    null = float(starts[cls]+ends[cls])
    best = None
    for a,(lo,hi) in enumerate(offsets):
        if seq[a]!=1 or hi<=lo:
            continue
        for b in range(a,min(a+base.OUTPUT,len(offsets))):
            start,end=offsets[b]
            if seq[b]!=1 or end<=start:
                break
            if not any(x<=lo<end<=y for x,y in ranges):
                continue
            score=float(starts[a]+ends[b])
            if best is None or score>best[0]:
                best=(score,lo,end)
    if best is None or best[0]<=null:
        return None
    return best[1],best[2]

def self_test():
    c,r=context([("2020","alpha beta"),("2021","gamma")])
    assert c[r[0][0]:r[0][1]]=="alpha beta" and c[r[1][0]:r[1][1]]=="gamma"
    # Strong question/date token and cross-source span are both excluded.
    assert best_span([0,99,10,3,2],[0,99,1,3,20],[(0,0),(0,4),(7,12),(13,17),(25,30)],[None,0,1,1,1],[(7,17),(25,30)],0)==(25,30)
    assert best_span([50,0],[50,0],[(0,0),(7,12)],[None,1],[(7,12)],0) is None
    assert best_span([0,99],[0,99],[(0,0),(1,4)],[None,1],[(7,12)],0) is None

def run(root):
    import torch, transformers
    from transformers import AutoTokenizer, AutoModelForQuestionAnswering
    ids, manifest=dev.pinned_inputs(root/"prepared")
    if len(ids)!=50 or sha(root/"past.json")!=base.PAST:
        raise ValueError("development pool drift")
    past=json.loads((root/"past.json").read_bytes())
    if past["control"]!=base.CONTROL or [r["case_id"] for r in past["rows"]]!=sorted(ids):
        raise ValueError("control drift")
    q=dev.read_selected(root/"prepared/queries.jsonl",ids)
    c=dev.read_selected(root/"prepared/corpus.jsonl",ids)
    enc={}
    for name,(_,rev) in base.MODELS.items():
        folder=root/name
        if (folder/"revision").read_text().strip()!=rev:
            raise ValueError("old tokenizer drift")
        enc[name]=base.encoder_for(AutoTokenizer.from_pretrained(folder,local_files_only=True,trust_remote_code=False),name)
    if sha(root/"gold-reader-input.json")!=previous.ORACLE:
        raise ValueError("oracle drift")
    oracle=json.loads((root/"gold-reader-input.json").read_bytes())
    if oracle["schema"]!=gold.SCHEMA or oracle["dataset"]!=DATASET_SHA256 or [x["case_id"] for x in oracle["rows"]]!=sorted(ids):
        raise ValueError("oracle cohort drift")
    folder=root/"extractive"
    files={f.name:sha(f) for f in sorted(folder.iterdir()) if f.is_file()}
    rev=(folder/"revision").read_text().strip()
    if len(rev)!=40 or not rev.startswith(REV_PREFIX) or files.get("model.safetensors")!=WEIGHT:
        raise ValueError("extractive model drift")
    tok=AutoTokenizer.from_pretrained(folder,local_files_only=True,trust_remote_code=False,use_fast=True)
    jobs=[]
    def add(cid,arm,cap,query,plan,old_count):
        jobs.append(dict(case_id=cid,arm=arm,cap=cap,question="As of "+query["question_date"]+": "+query["question"],pieces=plan["pieces"],old_input=old_count))
    for prior in past["rows"]:
        cid=prior["case_id"]
        frozen=base.frozen_arms(q[cid],c[cid],prior)
        sources,excluded=base.visible_sources(q[cid],c[cid])
        for arm in ("bm25","role"):
            shared=base.select_shared(frozen,arm,enc,base.CAP)
            rank,p,n=packing.whole_plan(q[cid],sources,prior["arms"][arm],enc,False)
            for policy,plan,counts in (("shared",shared,shared["counts"]),("rank",rank,n)):
                if any(k not in prior["arms"][arm]["pool"] or k in excluded for k,_,_ in plan["spans"]):
                    raise ValueError("source cutoff drift")
                add(cid,arm+"_"+policy,256,q[cid],plan,counts["flan"] if plan["spans"] else 0)
    for row in oracle["rows"]:
        if row["cap"] is not None:
            add(row["case_id"],"gold",row["cap"],row["row"],row["row"]["arms"]["gold"],row["counts"]["flan"])
    if len(jobs)!=239 or Counter(j["cap"] for j in jobs if j["arm"]=="gold")!={256:15,512:24}:
        raise ValueError("cohort drift")
    freeze=hashlib.sha256(json.dumps(jobs,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
    torch.set_num_threads(2)
    model=AutoModelForQuestionAnswering.from_pretrained(folder,local_files_only=True,trust_remote_code=False,use_safetensors=True).eval()
    cache,rows={},[]
    calls=inp=returned=0
    for j in jobs:
        ctx,ranges=context(j["pieces"])
        key=(j["case_id"],j["cap"],j["question"],ctx,tuple(ranges))
        if key not in cache:
            o=dict(status="no_plan",calls=0,input=0,required=0,returned=0,literal=None,ms=0)
            if j["pieces"]:
                encd=tok(j["question"],ctx,truncation=False,return_offsets_mapping=True,return_tensors="pt")
                seq=encd.sequence_ids()
                offsets=encd.pop("offset_mapping")[0].tolist()
                n=int(encd["input_ids"].shape[-1])
                o["required"]=n
                if n>j["cap"]:
                    o["status"]="over_budget"
                else:
                    cls=encd["input_ids"][0].tolist().index(tok.cls_token_id)
                    start=perf_counter()
                    with torch.inference_mode():
                        scores=model(**encd)
                    span=best_span(scores.start_logits[0].tolist(),scores.end_logits[0].tolist(),offsets,seq,ranges,cls)
                    o.update(status="abstain" if span is None else "hypothesis",calls=1,input=n,ms=round(1000*(perf_counter()-start),3))
                    if span is not None:
                        a,b=span
                        answer=ctx[a:b]
                        o.update(literal=base.literal(answer),returned=len(tok(answer,add_special_tokens=False)["input_ids"]))
                    calls+=1
                    inp+=n
                    returned+=o["returned"]
            cache[key]=o
        rows.append(dict(case_id=j["case_id"],arm=j["arm"],cap=j["cap"],old_input=j["old_input"],observation=cache[key]))
    if calls>239 or inp>239*512:
        raise ValueError("aggregate cap exceeded")
    dev.write_new(root/"extractive-receipts.json",dict(schema=SCHEMA,dataset=DATASET_SHA256,source=base.PAST,oracle=previous.ORACLE,input_digest=freeze,prepared_manifest=manifest,model=dict(model=MODEL,revision=rev,files=files,torch=str(torch.__version__),transformers=transformers.__version__),rows=rows,actual_calls=calls,actual_input=inp,actual_returned=returned))
    print("EXTRACTIVE_FROZEN",json.dumps(dict(calls=calls,input=inp,returned=returned,sha=sha(root/"extractive-receipts.json")),sort_keys=True),flush=True)

def score(root,data,digest):
    path=root/"extractive-receipts.json"
    if sha(path)!=digest:
        raise ValueError("receipt drift")
    p=json.loads(path.read_bytes())
    if p["schema"]!=SCHEMA or p["dataset"]!=DATASET_SHA256 or p["oracle"]!=previous.ORACLE or p["source"]!=base.PAST:
        raise ValueError("receipt identity drift")
    ids=json.loads((Path(__file__).parent/"protocol/development.case-ids.json").read_bytes())
    truth=gold.references(data,ids)
    prev=json.loads((root/"joint-premise-sanitized-score.json").read_bytes())
    prior_gold=json.loads((root/"gold-reader-score.json").read_bytes())
    if prev["summary"]["schema"]!="v8-joint-premises/1" or prior_gold["input_sha"]!=previous.ORACLE:
        raise ValueError("prior score drift")
    blind={r["case_id"]:r for r in prev["cases"]}
    g={r["case_id"]:r for r in prior_gold["rows"] if r["cap"] is not None}
    if set(blind)!=set(ids) or len(g)!=39 or len(p["rows"])!=239:
        raise ValueError("cohort drift")
    totals,diffs,matched,rows,seen={},{},{},[],set()
    for r in p["rows"]:
        cid,arm,cap=r["case_id"],r["arm"],r["cap"]
        if (cid,arm) in seen or cid not in ids or arm not in (*ARMS,"gold"):
            raise ValueError("invalid paired cell")
        seen.add((cid,arm))
        old=g[cid]["arms"]["flan"] if arm=="gold" else blind[cid]["arms"][arm]
        old_hit=old["literal_hit"] if arm=="gold" else old["literal"]
        if old["input"]!=r["old_input"] or cap!=(g[cid]["cap"] if arm=="gold" else 256):
            raise ValueError("old capacity drift")
        o=r["observation"];raw=truth[cid]
        abstain="_abs" in raw["question_id"]
        ref,_=base.reference_literal(raw["answer"])
        hit=None if abstain or ref is None else int(o["literal"]==ref)
        k=arm+"/"+str(cap)
        t=totals.setdefault(k,Counter())
        t.update(cases=1,answerable=int(not abstain),calls=o["calls"],input=o["input"],returned=o["returned"],old_input=old["input"],old_output=old["output"],false_proposal=int(abstain and o["status"]=="hypothesis"),answerable_abstain=int(not abstain and o["status"]=="abstain"))
        t[o["status"]]+=1
        if hit is not None and old_hit is not None:
            t.update(comparable=1,old_hit=old_hit,new_hit=hit)
            diffs.setdefault(k,[]).append(hit-old_hit)
            if o["calls"] and old["input"]>0:
                t.update(matched=1,matched_old_hit=old_hit,matched_new_hit=hit)
                matched.setdefault(k,[]).append(hit-old_hit)
        rows.append(dict(case_id=cid,arm=arm,cap=cap,category=raw["question_type"],old_hit=old_hit,new_hit=hit,status=o["status"],input=o["input"],required=o["required"],returned=o["returned"],ms=o["ms"]))
    if seen!={(cid,arm) for cid in ids for arm in ARMS}|{(cid,"gold") for cid in g}:
        raise ValueError("missing paired cells")
    for k,t in totals.items():
        ms=sorted(r["ms"] for r in rows if r["arm"]+"/"+str(r["cap"])==k and r["input"]>0)
        t["reader_p95_ms"]=ms[(95*len(ms)+99)//100-1] if ms else None
    summary=dict(schema=SCHEMA,receipt_sha=digest,model=p["model"],actual_calls=p["actual_calls"],actual_input=p["actual_input"],actual_returned=p["actual_returned"],generated_tokens=0,totals=totals,paired={k:base.paired(v) for k,v in diffs.items()},matched_paired={k:base.paired(v) for k,v in matched.items()},answer_accuracy=None,citation_entailment=None)
    dev.write_new(root/"extractive-sanitized-score.json",dict(summary=summary,rows=rows))
    print("EXTRACTIVE_SUMMARY",json.dumps(summary,sort_keys=True),flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage",choices=("self-test","run","score"))
    p.add_argument("root",type=Path,nargs="?")
    p.add_argument("--data",type=Path)
    p.add_argument("--digest")
    a=p.parse_args()
    if a.stage=="self-test":
        self_test()
    elif a.stage=="run":
        run(a.root)
    else:
        score(a.root,a.data,a.digest)
