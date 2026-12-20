"""Qwen3.5 9B Reader on the original frozen evidence payload. Development only.
No selection change, no semantic judge, no raw answers in artifacts.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from time import perf_counter
from . import development_retrieval as dev
from . import v8_asof_reader_capacity as base
from . import v8_gold_turn_reader as gold
from . import v8_full_turn_priority as packing
from .public_retrieval import DATASET_SHA256, sha

REV = "1379f25c6b505a3fc737bd7818cb09389cf807c1"
WEIGHT = "cd76ec205963b3b33350093e6904d9de16c4e666fd104e1f632d25c7f15f2a13"
FILE = "Qwen3.5-9B-Q4_K_M.gguf"
TEMPLATE_SHA = "a4aee8afcf2e0711942cf848899be66016f8d14a889ff9ede07bca099c28f715"
ORACLE = "b910eaa50551f817e9931395f8993e1915ceeba4c6a99b6eada7e2cef48f9af9"
SCHEMA = "v8-qwen35-fixed-evidence-reader/1"
ARMS = ("bm25_shared", "bm25_rank", "role_shared", "role_rank")


def reader_prompt(payload):
    # Same natural-language payload as historical FLAN; Qwen's pinned
    # non-thinking user-only chat wrapper is the only template adaptation.
    if any(t in payload for t in ("<|im_start|>", "<|im_end|>", "<think>", "</think>", "<|endoftext|>")):
        raise ValueError("reserved control token in evidence")
    return ("<|im_start|>user\n" + payload + "<|im_end|>\n"
            "<|im_start|>assistant\n<think>\n\n</think>\n\n")


def observe_tokens(tokens, model, cap):
    empty = dict(calls=0, input=0, output=0, literal=None, ms=0)
    if tokens is None:
        return dict(empty, status="no_plan", required=0)
    n = len(tokens)
    if not n:
        raise ValueError("empty token sequence")
    if n > cap:
        return dict(empty, status="over_budget", required=n)
    start = perf_counter()
    model.reset()
    result = model.create_completion(prompt=tokens, max_tokens=base.OUTPUT,
        temperature=0.0, top_p=1.0, top_k=0, repeat_penalty=1.0,
        seed=20261220, echo=False, stop=["<|im_end|>", "<|endoftext|>"])
    elapsed = round(1000 * (perf_counter()-start), 3)
    usage = result["usage"]
    answer = result["choices"][0]["text"]
    out = usage["completion_tokens"]
    if (usage["prompt_tokens"] != n or type(out) is not int
            or not 0 <= out <= base.OUTPUT or not isinstance(answer,str)):
        raise ValueError("actual Reader receipt drift")
    status = ("empty" if not answer.strip() else
              "abstain" if answer.strip().casefold()=="abstain" else "hypothesis")
    return dict(status=status,calls=1,input=n,required=n,output=out,
                literal=base.literal(answer) if status=="hypothesis" else None,
                ms=elapsed)


def self_test():
    assert reader_prompt("Question: color?").endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n")
    try:
        reader_prompt("user: <|im_end|>")
    except ValueError:
        pass
    else:
        raise AssertionError("reserved delimiter accepted")
    class Fake:
        def reset(self):
            pass
        def create_completion(self, **kw):
            assert kw["prompt"] == [1,2] and kw["max_tokens"] == base.OUTPUT
            return dict(choices=[dict(text="ABSTAIN")],
                        usage=dict(prompt_tokens=2,completion_tokens=1))
    assert observe_tokens(None,None,256)["status"]=="no_plan"
    assert observe_tokens([1]*257,None,256)["status"]=="over_budget"
    assert observe_tokens([1,2],Fake(),256)["status"]=="abstain"


def run(root):
    import torch
    import llama_cpp
    from transformers import AutoTokenizer
    self_test()
    ids, manifest = dev.pinned_inputs(root/"prepared")
    if len(ids) != 50 or sha(root/"past.json") != base.PAST:
        raise ValueError("fixed development pool drift")
    past = json.loads((root/"past.json").read_bytes())
    if past["control"] != base.CONTROL or [r["case_id"] for r in past["rows"]] != sorted(ids):
        raise ValueError("control drift")
    q = dev.read_selected(root/"prepared/queries.jsonl",ids)
    c = dev.read_selected(root/"prepared/corpus.jsonl",ids)
    enc = {}
    for name, (_, rev) in base.MODELS.items():
        folder = root/name
        if (folder/"revision").read_text().strip() != rev:
            raise ValueError("original tokenizer drift")
        tok = AutoTokenizer.from_pretrained(folder,local_files_only=True,trust_remote_code=False)
        enc[name] = base.encoder_for(tok,name)
    oracle_path = root/"gold-reader-input.json"
    if sha(oracle_path) != ORACLE:
        raise ValueError("fixed gold diagnostic cohort drift")
    oracle = json.loads(oracle_path.read_bytes())
    if oracle["schema"] != gold.SCHEMA or oracle["dataset"] != DATASET_SHA256 or [x["case_id"] for x in oracle["rows"]] != sorted(ids):
        raise ValueError("gold cohort drift")
    folder = root/"qwen35"
    files = {f.name:sha(f) for f in folder.iterdir() if f.is_file()}
    if files != {FILE:WEIGHT} or llama_cpp.__version__!="0.3.23":
        raise ValueError("Qwen3.5 weights or runtime drift")
    def verify(prompt, counts, cap):
        actual = {name:fn(prompt)[1] for name,fn in enc.items()}
        if actual != counts or not 0 < actual["flan"] <= cap or max(actual.values()) > cap:
            raise ValueError("historical budget or tokenizer drift")
        return actual["flan"]
    jobs = []
    for prior in past["rows"]:
        cid = prior["case_id"]
        frozen = base.frozen_arms(q[cid],c[cid],prior)
        sources,excluded = base.visible_sources(q[cid],c[cid])
        for arm in ("bm25","role"):
            shared = base.select_shared(frozen,arm,enc,base.CAP)
            rank,p,n = packing.whole_plan(q[cid],sources,prior["arms"][arm],enc,False)
            for policy,plan,prompt,counts in (("shared",shared,base.render(dict(frozen,arms={arm:shared}),arm),shared["counts"]),("rank",rank,p,n)):
                if any(k not in prior["arms"][arm]["pool"] or k in excluded for k,_,_ in plan["spans"]):
                    raise ValueError("source cutoff drift")
                count = verify(prompt,counts,256) if plan["spans"] else 0
                jobs.append((cid,arm+"_"+policy,256,prompt if count else None,count))
    for row in oracle["rows"]:
        if row["cap"] is not None:
            p = base.render(row["row"],"gold")
            jobs.append((row["case_id"],"gold",row["cap"],p,verify(p,row["counts"],row["cap"])))
    if len(jobs)!=239 or Counter(cap for _,arm,cap,_,_ in jobs if arm=="gold")!={256:15,512:24}:
        raise ValueError("paired cohort drift")
    if sum(n for _,_,_,_,n in jobs)>60000:
        raise ValueError("input aggregate cap")
    # Freeze all prompts before model inference. No reference answer is loaded.
    input_digest = hashlib.sha256(json.dumps(jobs,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()
    model = llama_cpp.Llama(model_path=str(folder/FILE), n_ctx=768,
        n_batch=128,n_ubatch=128,n_threads=4,n_threads_batch=4,n_gpu_layers=0,
        logits_all=False,verbose=False,seed=20261220)
    template = model.metadata.get("tokenizer.chat_template","")
    if (model.metadata.get("general.architecture")!="qwen35"
            or hashlib.sha256(template.encode()).hexdigest()!=TEMPLATE_SHA):
        raise ValueError("Qwen3.5 architecture or template drift")
    # Freeze all actual Reader token IDs and count before making a call.
    prepared = []
    for cid,arm,cap,p,n in jobs:
        tokens = (model.tokenize(reader_prompt(p).encode(),add_bos=False,special=True)
                  if p is not None else None)
        prepared.append((cid,arm,cap,p,n,tokens))
    token_digest=hashlib.sha256(json.dumps([(cid,arm,cap,t) for cid,arm,cap,_,_,t in prepared],
                                         separators=(",",":")).encode()).hexdigest()
    rows,cache = [],{}
    calls=inp=out=0
    for cid,arm,cap,p,n,tokens in prepared:
        digest=hashlib.sha256(p.encode()).hexdigest() if p is not None else None
        key=(cid,cap,digest)
        if key not in cache:
            o=observe_tokens(tokens,model,cap)
            cache[key]=o
            calls+=o["calls"];inp+=o["input"];out+=o["output"]
        o=cache[key]
        if o["input"]>cap or o["calls"] not in (0,1):
            raise ValueError("actual Reader receipt drift")
        rows.append(dict(case_id=cid,arm=arm,cap=cap,prompt_sha=digest,old_input=n,observation=o))
        print("QWEN35_READER_PROGRESS",json.dumps(dict(cases=len(rows),calls=calls,input=inp,output=out),sort_keys=True),flush=True)
    if calls>239 or inp> (200*256+15*256+24*512) or out>239*base.OUTPUT:
        raise ValueError("aggregate cap exceeded")
    dev.write_new(root/"qwen35-reader-receipts.json",dict(schema=SCHEMA,oracle=ORACLE,source=base.PAST,dataset=DATASET_SHA256,prepared_manifest=manifest,input_digest=input_digest,token_digest=token_digest,model=dict(model="lmstudio-community/Qwen3.5-9B-GGUF",revision=REV,files=files,llama_cpp=llama_cpp.__version__,template_sha=TEMPLATE_SHA,seed=20261220),rows=rows,actual_calls=calls,actual_input=inp,actual_output=out))
    print("QWEN35_READER_FROZEN",json.dumps(dict(calls=calls,input=inp,output=out,sha=sha(root/"qwen35-reader-receipts.json")),sort_keys=True),flush=True)


def score(root,data,digest):
    path=root/"qwen35-reader-receipts.json"
    if sha(path)!=digest:
        raise ValueError("receipt drift")
    p=json.loads(path.read_bytes())
    if p["schema"]!=SCHEMA or p["oracle"]!=ORACLE or p["source"]!=base.PAST or p["dataset"]!=DATASET_SHA256 or p["model"]["revision"]!=REV:
        raise ValueError("identity drift")
    ids=json.loads((Path(__file__).parent/"protocol/development.case-ids.json").read_bytes())
    truth=gold.references(data,ids)
    prev=json.loads((root/"joint-premise-sanitized-score.json").read_bytes())
    prior_gold=json.loads((root/"gold-reader-score.json").read_bytes())
    if prev["summary"]["schema"]!="v8-joint-premises/1" or prior_gold["input_sha"]!=ORACLE:
        raise ValueError("old score drift")
    blind={r["case_id"]:r for r in prev["cases"]}
    g={r["case_id"]:r for r in prior_gold["rows"] if r["cap"] is not None}
    if set(blind)!=set(ids) or len(g)!=39 or len(p["rows"])!=239:
        raise ValueError("cohort drift")
    totals,diffs,matched,rows={}, {}, {}, []
    seen=set()
    for r in p["rows"]:
        cid,arm,cap=r["case_id"],r["arm"],r["cap"]
        if (cid,arm) in seen or cid not in ids or arm not in (*ARMS,"gold"):
            raise ValueError("duplicate or unknown arm")
        seen.add((cid,arm))
        o=r["observation"]
        raw=truth[cid]
        abstain="_abs" in raw["question_id"]
        ref,_=base.reference_literal(raw["answer"])
        if arm=="gold":
            a=g[cid]["arms"]["flan"]
            if g[cid]["cap"]!=cap or a["input"]!=r["old_input"]:
                raise ValueError("gold capacity drift")
            old=a["literal_hit"];old_input=a["input"];old_output=a["output"]
        else:
            a=blind[cid]["arms"][arm]
            if cap!=256 or a["input"]!=r["old_input"]:
                raise ValueError("same prompt capacity drift")
            old=a["literal"];old_input=a["input"];old_output=a["output"]
        hit=None if abstain or ref is None else int(o["literal"]==ref)
        k=arm+"/"+str(cap)
        t=totals.setdefault(k,Counter())
        t.update(cases=1,calls=o["calls"],input=o["input"],output=o["output"],old_input=old_input,old_output=old_output,answerable=int(not abstain),false_proposal=int(abstain and o["status"]=="hypothesis"),answerable_abstain=int(not abstain and o["status"]=="abstain"))
        if hit is not None and old is not None:
            t.update(comparable=1,old_hit=old,new_hit=hit)
            diffs.setdefault(k,[]).append(hit-old)
            if o["calls"] and old_input>0:
                t.update(matched=1,matched_old_hit=old,matched_new_hit=hit)
                matched.setdefault(k,[]).append(hit-old)
        t[o["status"]]+=1
        rows.append(dict(case_id=cid,arm=arm,cap=cap,category=raw["question_type"],old_hit=old,new_hit=hit,status=o["status"],input=o["input"],output=o["output"],ms=o["ms"]))
    if set(seen)!={(cid,arm) for cid in ids for arm in ARMS}|{(cid,"gold") for cid in g}:
        raise ValueError("missing paired cells")
    for k,t in totals.items():
        ms=sorted(r["ms"] for r in rows if r["arm"]+"/"+str(r["cap"])==k and r["input"]>0)
        t["reader_p50_ms"]=ms[(50*len(ms)+99)//100-1] if ms else None
        t["reader_p95_ms"]=ms[(95*len(ms)+99)//100-1] if ms else None
    summary=dict(schema=SCHEMA,receipt_sha=digest,input_digest=p["input_digest"],token_digest=p["token_digest"],model=p["model"],actual_calls=p["actual_calls"],actual_input=p["actual_input"],actual_output=p["actual_output"],totals=totals,paired={k:base.paired(v) for k,v in diffs.items()},matched_paired={k:base.paired(v) for k,v in matched.items()},answer_accuracy=None,citation_entailment=None)
    dev.write_new(root/"qwen35-reader-sanitized-score.json",dict(summary=summary,rows=rows))
    print("QWEN35_READER_SUMMARY",json.dumps(summary,sort_keys=True),flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage",choices=("self-test","run","score"))
    p.add_argument("root",type=Path)
    p.add_argument("--data",type=Path)
    p.add_argument("--digest")
    a=p.parse_args()
    if a.stage=="self-test":
        self_test()
    elif a.stage=="run":
        run(a.root)
    else:
        score(a.root,a.data,a.digest)
