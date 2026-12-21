"""Replan the SAME guarded pool using the actual Qwen template/tokenizer.

The fixed FLAN packet experiment is the immutable negative control; only the
counting/template-aware planning differs. No answer labels before freezing.
"""
import asyncio
from collections import Counter
from dataclasses import replace
import hashlib
import json
from math import ceil
from pathlib import Path
import sys
import tempfile

from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from . import v8_multisource_reader as multi

h, src, plan = multi.h, multi.src, multi.plan
CAP, OUT = multi.CAP, multi.OUT

def bind(count):
    adapter=multi.MultiReader(plan.forbidden,count_output=count)
    binding=ModelBinding(task="reader",endpoint="local",adapter_id="qwen35-planner",
                         adapter=adapter,context_tokens=CAP+OUT,max_output_tokens=OUT,count_mode="exact")
    route=RouteRequest(task="reader",endpoint="local",authorized_ids={"qwen35-planner"},
                       input_tokens=CAP,output_tokens=OUT,min_count_mode="exact")
    runtime=ModelRuntime(ModelRouter([binding]),authorize=plan.forbidden,
                         count_input=lambda b,args:count(b.adapter.render(args[0])))
    return runtime,runtime.bind(route)

async def replan(db,q,corpus,ranker,prior,planner,count,read,*,on_plans=None):
    question=q["question"]
    rows=src.ranked(question,corpus,role_aware=ranker=="role_aware")
    if (src.stable(question)!=prior["question_digest"]
            or [[r.source_id,len(r.text)] for r in rows]!=prior["ranking"]
            or {r.source_id:src.stable(r.text) for r in rows}!=prior["source_digests"]):
        raise ValueError("fixed candidate identity drift")
    scope=src.MemoryScope("development",session_id=q["case_id"])
    pipe=plan.EnvelopePool(await src.seed(db,scope,question,rows))
    pipe.arm="envelope"
    async with src.AgentMemory.local(db,scope=scope,recall_pipeline=pipe,
                                    limits=src.CANDIDATE_LIMITS) as memory:
        query,bundle,_=await memory._evidence_candidates(question)
        plan.require_validated_delivery(bundle)
        guard=[m.id for m in bundle.relevant_memories]
        if guard!=prior["arms"]["envelope"]["guarded"] or pipe.last!=prior["arms"]["envelope"]["packed"]:
            raise ValueError("fixed guard drift")
        # Never pass actual control markers to the model's special-token parser.
        try:
            multi.wrap(multi.SYSTEM,question)
            for item in bundle.relevant_memories:
                multi.wrap(multi.SYSTEM,item.text)
        except ValueError:
            no=dict(status="unsafe_input",calls=0,spans=[],tokens=0)
            return dict(envelope=no,joint_rescue=no)
        snap=plan.snapshot_delivery_bundle(bundle)
        counter=planner.evidence_counter(query,CAP)
        diagnostics={}
        expected=plan.ranked_evidence(question,snap,count_input=counter,input_budget=CAP,
                                     item_limit=src.DEPTH,diagnostics=diagnostics)
        first=await memory.prepare_evidence(question,reader=planner,input_budget=CAP)
        if expected!=first or pipe.last!=prior["arms"]["envelope"]["packed"]:
            raise ValueError("native preparation mismatch")
        plans={"envelope":first,"joint_rescue":first}
        premises,updates=plan.joint_witness_plan(question,snap,diagnostics,first,counter,
                            budget=CAP,preserve_baseline=True,rescue_only=True)
        if premises:
            candidate=await memory.prepare_evidence(question,premises,reader=planner,
                                        input_budget=CAP,item_limit=src.DEPTH)
            direct=plan.minimum_evidence(snap,question,premises,count_input=counter,
                                        input_budget=CAP,item_limit=src.DEPTH)
            if candidate!=direct or pipe.last!=prior["arms"]["envelope"]["packed"]:
                raise ValueError("joint preparation mismatch")
            plan.require_primary_and_updates(candidate,premises,updates)
            if candidate.status=="covered":
                if not plan.preserves_spans(src.coordinates(first.citations),src.coordinates(candidate.citations)):
                    raise ValueError("joint rescue dropped baseline")
                plans["joint_rescue"]=replace(candidate,status="partial")
        if on_plans is not None:
            return await on_plans(memory, question, plans, snap, diagnostics, counter, planner, read)
        result={}
        for arm,p in plans.items():
            spans=src.coordinates(p.citations)
            if not spans:
                if p.prompt or p.input_tokens:
                    raise ValueError("unexpected empty packet")
                result[arm]=dict(status="no_plan",calls=0,spans=[],tokens=0,plan_status=p.status)
                continue
            if (p.status!="partial" or p.input_tokens!=count(multi.MultiReader.render(p.prompt))
                    or not 0<p.input_tokens<=CAP):
                raise ValueError("actual Qwen plan exceeds budget")
            if arm=="joint_rescue" and p==first:
                result[arm]=result["envelope"]
                continue
            rec=await read(memory,question,p.citations,p.prompt)
            if rec["calls"]!=1 or rec["input"]!=p.input_tokens:
                raise ValueError("planned evidence did not reach actual Reader")
            result[arm]=dict(**rec,spans=spans,tokens=p.input_tokens,plan_status=p.status)
    return result

async def freeze(root,digest):
    trace,blind=root/"envelope-trace.json",root/"blind.json"
    frozen=json.loads(trace.read_bytes())
    if (src.sha(trace)!=digest or frozen["blind_sha256"]!=src.sha(blind)
            or frozen["data_sha256"]!=src.DATASET_SHA256 or frozen["schema"]!=plan.SCHEMA
            or frozen["budget"]!=CAP or frozen["model_calls"]!=0
            or len(frozen["rows"])!=50 or {x["case_id"] for x in frozen["rows"]}!=plan.development_ids()):
        raise ValueError("blind input drift")
    count,predict,usage=multi.load(root/"qwen35")
    runtime,planner=bind(count)
    read=multi.runner(count,predict)
    results={}
    with tempfile.TemporaryDirectory() as tmp:
        for i,(raw,f) in enumerate(zip(json.loads(blind.read_bytes())["rows"],frozen["rows"],strict=True)):
            q,c=raw["query"],raw["corpus"]
            if set(q)!={"question","case_id","question_date"} or q["case_id"]!=f["case_id"]:
                raise ValueError("query drift")
            c=plan.visible(q,c,{s["source_id"]:s["occurred_at"] for s in c["sessions"]})
            results[q["case_id"]]={}
            for ranker in plan.RANKERS:
                results[q["case_id"]][ranker]=await replan(Path(tmp)/f"{i}-{ranker}.db",
                    q,c,ranker,f["rankers"][ranker],planner,count,read)
            if runtime.receipts:
                raise ValueError("planner called a model")
            print("REPLAN_CASE",i+1,"calls",usage["calls"],flush=True)
    src.dev.write_new(root/"native.json",dict(trace=digest,model=multi.REV,usage=dict(usage),rows=results))

def old_rows(log):
    rows={}
    aggregate=None
    for line in log.read_text().splitlines():
        if "MULTI_CASE {" in line:
            row=json.loads(line.split("MULTI_CASE ",1)[1])
            if row["case_id"] in rows:
                raise ValueError("duplicate fixed packet case")
            rows[row["case_id"]]=row
        elif "MULTISOURCE {" in line:
            aggregate=json.loads(line.split("MULTISOURCE ",1)[1])
    if (len(rows)!=50 or aggregate is None
            or aggregate["trace_sha"]!="5526e64bde575b851893db3caee9a1fc37b552d67287b32503ba8622b9ff1c7b"
            or aggregate["model"]!=multi.REV or aggregate["usage"]!={"calls":56,"input":3807,"output":204}):
        raise ValueError("fixed packet historical control mismatch")
    return rows

def score(root,digest,data,log):
    path=root/"native.json"
    trace=json.loads(path.read_bytes())
    source=json.loads((root/"envelope-score.json").read_bytes())
    expected=plan.development_ids()
    if (src.sha(path)!=digest or trace["trace"]!=source["trace_sha256"] or trace["model"]!=multi.REV
            or src.sha(data)!=src.DATASET_SHA256 or set(trace["rows"])!=expected or len(source["cases"])!=50):
        raise ValueError("score identity drift")
    fixed=old_rows(log)
    if set(fixed)!=expected:
        raise ValueError("fixed cohort drift")
    truth={key:r for r in json.loads(data.read_bytes())
           if (key:="case-"+src.stable(r["question_id"])[:24]) in expected}
    totals,times,cases,control={},{},[],[]
    for row in source["cases"]:
        key=row["case_id"]
        raw=truth.pop(key)
        gold={} if "_abs" in raw["question_id"] else src.labels(raw)
        ref=src.literal_digest(raw["answer"]) if gold else None
        record=trace["rows"][key]
        summary={}
        old=fixed[key]
        if (old["answerable"]!=int(bool(gold)) or old["comparable"]!=int(bool(ref))):
            raise ValueError("fixed cohort label drift")
        for ranker in plan.RANKERS:
            prior=row["rankers"][ranker]
            names=("baseline_full","baseline_complete","baseline_tokens","joint_full",
                   "joint_complete","joint_tokens","joint_trials")
            control.append(" ".join([key,ranker]+[str(prior[k]) for k in names]))
            for arm,prefix in zip(plan.ARMS,("baseline","joint"),strict=True):
                name=ranker+"_"+prefix
                rec=record[ranker][arm]
                if old["arms"][name]["complete"]!=prior[prefix+"_complete"]:
                    raise ValueError("fixed evidence result drift")
                cov=src.coverage(rec["spans"],gold)
                m=h.metrics(rec,gold,ref,cov["all_full"])
                del m["raw_exact"]
                cite=src.coverage(rec.get("declared",[]),gold)["all_full"]
                m.update(full_turns=cov["full_turns"],full_cite=cite,
                         exact_full_cite=m["exact"]*cite,
                         multi=int(len(gold)>1),multi_complete=int(len(gold)>1)*cov["all_full"],
                         multi_full_cite=int(len(gold)>1)*cite,multi_exact=int(len(gold)>1)*m["exact"],
                         overflow=int(rec["status"]=="retokenized_overflow"),
                         explicit_abstain=int(rec["status"]=="explicit_abstain"),
                         unsafe=int(rec["status"]=="unsafe_input"),
                         invalid=int(rec["status"] not in ("accepted","explicit_abstain","no_plan",
                                      "unsafe_input","retokenized_overflow")))
                summary[name]=m
                totals.setdefault(name,Counter()).update(m)
                if rec["calls"]:
                    times.setdefault(name,[]).append(rec["ms"])
        cases.append(dict(case_id=key,answerable=int(bool(gold)),comparable=int(bool(ref)),arms=summary))
    if (truth or sum(c["comparable"] for c in cases)!=39 or sum(c["answerable"] for c in cases)!=44
            or hashlib.sha256("\n".join(sorted(control)).encode()).hexdigest()!=h.CONTROL):
        raise ValueError("historical control drift")
    comparisons={}
    for name in totals:
        diff=[c["arms"][name]["exact"]-fixed[c["case_id"]]["arms"][name]["exact"]
              for c in cases if c["comparable"]]
        cdiff=[c["arms"][name]["complete"]-fixed[c["case_id"]]["arms"][name]["complete"]
               for c in cases if c["answerable"]]
        comparisons[name]=dict(exact_gain=diff.count(1),exact_loss=diff.count(-1),
                       exact_delta_pp=100*sum(diff)/len(diff),exact_ci95_pp=multi.interval(diff),
                       complete_gain=cdiff.count(1),complete_loss=cdiff.count(-1),
                       complete_delta_pp=100*sum(cdiff)/len(cdiff),
                       complete_ci95_pp=multi.interval(cdiff))
    for name,t in times.items():
        totals[name]["dispatch_p50_ms"]=sorted(t)[ceil(.5*len(t))-1]
        totals[name]["dispatch_p95_ms"]=sorted(t)[ceil(.95*len(t))-1]
    print("NATIVE_QWEN",json.dumps(dict(model=multi.REV,trace_sha=digest,usage=trace["usage"],
                       qa_accuracy=None,totals=totals,comparisons=comparisons),sort_keys=True),flush=True)
    for c in cases:
        print("NATIVE_CASE",json.dumps(c,separators=(",",":")))

if __name__=="__main__":
    op,root,digest,*rest=sys.argv[1:]
    if op=="freeze":
        asyncio.run(freeze(Path(root),digest))
    elif op=="score":
        score(Path(root),digest,Path(rest[0]),Path(rest[1]))
    else:
        raise ValueError("unknown command")
