"""V8-26 evaluator-only Qwen budget diagnosis. No inference and no strategy selection.

Freeze actual SDK plans before opening labels. Compare with the prior native
control. Measure a bounded canonical family (whole marked body / role+body /
omitted) in the exact Reader chronological rendering. This is not a global
semantic sufficiency oracle; no gold text, span, or winning plan is exported.
"""
import asyncio
from collections import Counter
from itertools import product
import json
from pathlib import Path
import sys
import tempfile

from . import v8_qwen_native_budget as native
from . import v8_qwen_compact_budget as control

multi, src, plan = native.multi, native.src, native.plan
CAP = multi.CAP
SCHEMA = "v8-qwen-oracle/1"

def family(question, ordered, texts, gold, count):
    if len(ordered) != len(set(ordered)) or len(ordered) > src.DEPTH:
        raise ValueError("invalid guarded order")
    options = []
    for key in ordered:
        if key not in gold:
            continue
        a, b = gold[key]
        body = texts[key]
        if not 0 <= a < b <= len(body):
            raise ValueError("invalid label bounds")
        options.append((None, (key, a, b), (key, 0, len(body))))
    min_all = None
    tested = 0
    best = {cap: 0 for cap in (256, 384, 512)}
    for variant in product(*options):
        spans = [v for v in variant if v is not None]
        if not spans:
            continue
        evidence = [dict(id=k, start=a, end=b, text=texts[k][a:b])
                    for k,a,b in spans]
        tokens = count(multi.MultiReader.render(json.dumps(
            dict(question=question, evidence=evidence), ensure_ascii=False)))
        if type(tokens) is not int or tokens <= 0:
            raise ValueError("invalid exact count")
        tested += 1
        for cap in best:
            if tokens <= cap:
                best[cap] = max(best[cap], len(spans))
        if len(spans) == len(gold):
            min_all = tokens if min_all is None else min(min_all, tokens)
    return dict(min_all=min_all, max_turns=best, trials=tested)

async def freeze(root, digest):
    trace, blind = root/"envelope-trace.json", root/"blind.json"
    frozen = json.loads(trace.read_bytes())
    if (src.sha(trace)!=digest or frozen["blind_sha256"]!=src.sha(blind)
            or frozen["data_sha256"]!=src.DATASET_SHA256 or frozen["schema"]!=plan.SCHEMA
            or frozen["budget"]!=CAP or frozen["model_calls"]!=0
            or len(frozen["rows"])!=50
            or {x["case_id"] for x in frozen["rows"]}!=plan.development_ids()):
        raise ValueError("blind identity drift")
    count, _, usage = multi.load(root/"qwen35")
    runtime, planner = native.bind(count)
    async def forbidden(*args, **kwargs):
        raise AssertionError("no Reader dispatch in oracle audit")
    async def observe(memory, question, plans, bundle, diagnostics, counter, planner, read):
        p = plans["joint_rescue"]
        if p.citations and (not 0 < p.input_tokens <= CAP or
                count(multi.MultiReader.render(p.prompt)) != p.input_tokens):
            raise ValueError("actual packet count drift")
        return dict(spans=src.coordinates(p.citations), tokens=p.input_tokens or 0,
                    ordered=[m.id for m in sorted(bundle.relevant_memories,
                                                   key=lambda m:(m.occurred_at,m.id))],
                    unsafe=False)
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        for i,(raw,f) in enumerate(zip(json.loads(blind.read_bytes())["rows"],frozen["rows"],strict=True)):
            q,c=raw["query"],raw["corpus"]
            if set(q)!={"case_id","question","question_date"} or q["case_id"]!=f["case_id"]:
                raise ValueError("query drift")
            c=plan.visible(q,c,{s["source_id"]:s["occurred_at"] for s in c["sessions"]})
            results[q["case_id"]]={}
            for ranker in plan.RANKERS:
                prior=f["rankers"][ranker]
                p=await native.replan(Path(tmp)/f"{i}-{ranker}.db",q,c,ranker,prior,
                                      planner,count,forbidden,on_plans=observe)
                if "ordered" not in p:
                    if p["envelope"]["status"]!="unsafe_input":
                        raise ValueError("unexpected planner status")
                    p=dict(spans=[],tokens=0,ordered=[],unsafe=True)
                elif set(p["ordered"])!=set(prior["arms"]["envelope"]["guarded"]):
                    raise ValueError("guarded order drift")
                results[q["case_id"]][ranker]=p
            if runtime.receipts or usage:
                raise ValueError("model called during freeze")
    src.dev.write_new(root/"oracle-freeze.json",dict(schema=SCHEMA,trace=digest,model=multi.REV,
                       system=control.digest(multi.SYSTEM),calls=0,rows=results))

def score(root,digest,data,log):
    path=root/"oracle-freeze.json"
    trace=json.loads(path.read_bytes())
    source_path=root/"envelope-trace.json"
    source=json.loads(source_path.read_bytes())
    expected=plan.development_ids()
    if (src.sha(path)!=digest or trace["trace"]!=src.sha(source_path)
            or trace["schema"]!=SCHEMA or trace["model"]!=multi.REV
            or trace["system"]!=control.digest(multi.SYSTEM) or trace["calls"]!=0
            or src.sha(data)!=src.DATASET_SHA256 or set(trace["rows"])!=expected):
        raise ValueError("score identity drift")
    old, prior=control.parse(log.read_text())
    if old["trace_sha"]!=control.OLD_TRACE or old["usage"]!=control.OLD_USAGE:
        raise ValueError("historical control drift")
    for arm in control.ARMS:
        if tuple(old["totals"][arm][k] for k in control.FIELDS)!=control.OLD_TOTALS[arm]:
            raise ValueError("historical totals drift")
    if set(prior)!=expected:
        raise ValueError("historical cohort drift")
    count, _, usage=multi.load(root/"qwen35")
    pools={row["case_id"]:row["rankers"] for row in source["rows"]}
    totals={r:Counter() for r in plan.RANKERS}
    cases=[]
    for raw in json.loads(data.read_bytes()):
        key="case-"+src.stable(raw["question_id"])[:24]
        if key not in pools:
            continue
        rankers=pools.pop(key)
        gold={} if "_abs" in raw["question_id"] else src.labels(raw)
        cutoff=plan.timestamp(raw["question_date"])
        visible=set()
        texts={}
        needed=set(gold)
        for pool in rankers.values():
            needed.update(pool["source_digests"])
        for s,(date,session) in enumerate(zip(raw["haystack_dates"],raw["haystack_sessions"],strict=True)):
            for i,turn in enumerate(t for t in session if t["role"] in ("user","assistant")):
                k=f"session-{s:04d}.t{i:04d}"
                if k in needed:
                    texts[k]=turn["role"]+": "+turn["content"]
                    if plan.timestamp(date)<=cutoff:
                        visible.add(k)
        for ranker,pool in rankers.items():
            p=trace["rows"][key][ranker]
            hist=prior[key]["arms"][ranker+"_joint"]
            cov=src.coverage(p["spans"],gold)
            if (src.stable(raw["question"])!=pool["question_digest"]
                    or any(k not in visible or src.stable(texts[k])!=v
                           for k,v in pool["source_digests"].items())
                    or cov["all_full"]!=hist["complete"] or cov["full_turns"]!=hist["full_turns"]
                    or p["tokens"]!=hist["input"] or bool(p["spans"])!=bool(hist["calls"])):
                raise ValueError("historical packet/source drift")
            t=totals[ranker]
            t["cases"]+=1
            if not gold:
                t["abstention"]+=1
                continue
            t["answerable"]+=1
            guarded=set(p["ordered"])
            present=set(gold)<=guarded
            f=family(raw["question"],p["ordered"],texts,gold,count)
            if p["unsafe"]:
                outcome="unsafe"
            elif not set(gold)<=visible:
                outcome="time_unavailable"
            elif not set(gold)<=set(pool["source_digests"]):
                outcome="candidate_missing"
            elif not present:
                outcome="admission_or_guard_missing"
            elif cov["all_full"]:
                outcome="native_complete"
            elif f["max_turns"][CAP]==len(gold):
                outcome="canonical_feasible_native_incomplete"
            else:
                outcome="canonical_family_over_budget"
            t[outcome]+=1
            t["trials"]+=f["trials"]
            for cap,n in f["max_turns"].items():
                t[f"family_full_{cap}"]+=int(n==len(gold))
            t["full_gold_in_pool"]+=int(present)
            if present and f["min_all"] is not None:
                t["sum_min_all_tokens"]+=f["min_all"]
            t["complete_reader_abstain"]+=int(bool(cov["all_full"]) and bool(hist["explicit_abstain"]))
            cases.append(dict(case_id=key,ranker=ranker,outcome=outcome,min_all_tokens=f["min_all"],native_tokens=p["tokens"],native_complete=cov["all_full"],native_abstain=hist["explicit_abstain"],native_exact=hist["exact"]))
    if pools or usage or any(t["cases"]!=50 or t["answerable"]!=44 for t in totals.values()):
        raise ValueError("cohort or usage drift")
    for case in cases:
        print("ORACLE_CASE",json.dumps(case,sort_keys=True),flush=True)
    print("QWEN_ORACLE",json.dumps(dict(schema=SCHEMA,trace=digest,model=multi.REV,
          scope="evaluator-only canonical family, not semantic QA",model_calls=0,
          qa_accuracy=None,totals=totals),sort_keys=True),flush=True)

if __name__=="__main__":
    op,root,digest,*rest=sys.argv[1:]
    if op=="freeze":
        asyncio.run(freeze(Path(root),digest))
    elif op=="score":
        score(Path(root),digest,*(Path(p) for p in rest))
    else:
        raise ValueError("unknown command")
