"""Shadow BM25 fragment fallback for previously blocked requests.

No default policy change: this deliberately tests a different representation,
not removal of mandatory evidence from a trusted path. No labels before
prediction seal. Same candidate IDs, Qwen model and 256/48 caps as baseline.
"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import re
from time import perf_counter

from .public_retrieval import DATASET_SHA256, sha, stable, terms
from .v8_bm25_oracle_qa_probe import load_sealed, save, reader_dependencies, read_one, validate_meter

SCHEMA = "v8-shadow-fragment-fallback/1"
PLAN_SHA = "9ca36b085d32deeab7ba2d40f20bfc1de4f790bd8a67fcce1ad5c1f250ca1bff"
INPUT, OUTPUT, MAX_CALLS = 256, 48, 30
STOP = set("a an the i me my we our you your he she they it its was were is are be been did do does had has have to of for in on at by with from as and or that this what how which who when where why".split())


def keywords(text):
    return set(terms(text)) - STOP


def intervals(text):
    """Whole one- or two-sentence contiguous original intervals, no truncation."""
    starts = [0]
    ends = []
    for m in re.finditer(r"(?<=[.!?])\s+|\n+", text):
        ends.append(m.start())
        starts.append(m.end())
    ends.append(len(text))
    valid = []
    for a,b in zip(starts,ends,strict=True):
        while a < b and text[a].isspace():
            a += 1
        while b > a and text[b-1].isspace():
            b -= 1
        if a < b:
            valid.append((a,b))
    return sorted(set(valid + [(a,d) for (a,b),(c,d) in zip(valid,valid[1:])]))


def select_spans(question, ids, source, render, count):
    """Bounded weighted uncovered-term search. Relevance is not sufficiency."""
    if len(ids) > 8 or len(set(ids)) != len(ids) or not set(ids) <= set(source):
        raise ValueError("invalid candidate pool")
    q = keywords(question)
    if not q or not ids:
        return [], None, 0
    docs = [keywords(source[k].text) for k in ids]
    weights = {t:math.log(1+(len(ids)-sum(t in d for d in docs)+.5)/(sum(t in d for d in docs)+.5)) for t in q}
    pool = []
    for rank,k in enumerate(ids):
        text = source[k].text
        choices = []
        for a,b in intervals(text):
            hit = q.intersection(keywords(text[a:b]))
            if hit:
                val = sum(weights[t] for t in sorted(hit))
                choices.append((-val,b-a,a,b,hit))
        # Keep a bounded, deterministic search; short ties win.
        choices.sort(key=lambda c:c[:4])
        for _,_,a,b,hit in choices[:4]:
            pool.append((rank,k,a,b,hit))
    selected, covered, last, last_count = [], set(), None, 0
    scans = 0
    while len(selected) < 4:
        options = []
        for rank,k,a,b,hit in pool:
            if k in {v[0] for v in selected} or not hit-covered:
                continue
            trial = sorted(selected+[[k,a,b]], key=lambda v:(source[v[0]].occurred_at,v[0],v[1]))
            try:
                prompt = render(trial)
            except ValueError as exc:
                if str(exc) != "reserved control token in prompt":
                    raise
                continue
            n = count(prompt)
            scans += 1
            if type(n) is not int or n <= 0:
                raise ValueError("invalid tokenizer count")
            if n > INPUT:
                continue
            gain = sum(weights[t] for t in sorted(hit-covered))
            options.append((-gain/max(1,n-last_count),-gain,n,rank,a,b,k,trial,prompt,hit))
        if not options:
            break
        best = min(options,key=lambda o:o[:7])
        selected,last,last_count = best[7],best[8],best[2]
        covered.update(best[9])
    if scans > 128:
        raise ValueError("search bound exceeded")
    return selected,last,scans


def packet(q, spans, source):
    qa,_,_ = reader_dependencies()
    evidence, seen = [], set()
    for k,a,b in spans:
        if k in seen or k not in source or type(a) is not int or type(b) is not int or not 0 <= a < b <= len(source[k].text):
            raise ValueError("invalid original span")
        seen.add(k)
        text = source[k].text
        role, sep, _ = text.partition(": ")
        if not sep or role not in ("user","assistant"):
            raise ValueError("unknown source role")
        # Carry authenticated role metadata for an interior original interval.
        # This is explicitly a representation change, not an original quote.
        fragment = text[a:b] if a == 0 else role + ": " + text[a:b]
        evidence.append([len(evidence)+1, source[k].occurred_at, fragment])
    return qa.render(q["question"],q["question_date"],evidence)


def generate(prepared, model, plan_path):
    qa, diag, turns = reader_dependencies()
    plan = load_sealed(plan_path, PLAN_SHA)
    pins,cases = qa.inputs(prepared)
    if (plan["schema"]!=diag.SCHEMA or plan["inputs"]!=pins
            or plan["reader_revision"]!=qa.READER_REV or plan["packer_sha"]!=qa.PACKER_SHA
            or len(cases)!=50 or len(plan["rows"])!=50):
        raise ValueError("baseline identity drift")
    count,predict,usage = qa.load_reader(model)
    rows = []
    for (q,rec),p in zip(cases,plan["rows"],strict=True):
        if p["case_id"]!=q["case_id"] or p["ids"]!=diag.ids_for(q,rec):
            raise ValueError("candidate drift")
        source = turns(rec)
        spans,prompt,scans = [],None,0
        start = perf_counter()
        if p["spans"]:
            if count(qa.packet_text(q["question"],q["question_date"],p["spans"],source))!=p["input"]:
                raise ValueError("historical ready count drift")
            blocked = "historical_ready_not_rerun"
        else:
            if p["input"] or p["status"]=="ready":
                raise ValueError("historical blocked drift")
            spans,prompt,scans = select_spans(q["question"],p["ids"],source,lambda s:packet(q,s,source),count)
            blocked = "no_fragment_fit"
        selection_ms = round(1000*(perf_counter()-start),3)
        if prompt is not None and usage["calls"]>=MAX_CALLS:
            raise ValueError("fallback call limit")
        r = read_one(prompt,spans,count,predict,blocked=blocked)
        rows.append(dict(case_id=q["case_id"],prior_ready=bool(p["spans"]),spans=spans,
                         scans=scans,selection_ms=selection_ms,**r))
        print("SHADOW_FRAGMENT_CASE",len(rows),flush=True)
    validate(rows,usage)
    return dict(schema=SCHEMA,formal_gate=False,plan_sha=PLAN_SHA,reader_revision=qa.READER_REV,usage=dict(usage),rows=rows)


def validate(rows,usage):
    validate_meter(rows,usage)
    if sum(r["prior_ready"] for r in rows)!=20 or usage.get("calls",0)>MAX_CALLS:
        raise ValueError("fixed dispatch cohort drift")
    for r in rows:
        if (type(r["prior_ready"]) is not bool or not 0<=r["scans"]<=128
                or len(r["spans"])>4 or len({s[0] for s in r["spans"]})!=len(r["spans"])
                or any(c not in r["spans"] for c in r["cited"])
                or bool(r["calls"])!=bool(r["spans"])
                or (r["prior_ready"] and (r["calls"] or r["status"]!="historical_ready_not_rerun"))):
            raise ValueError("invalid fallback trace")


def score(pred,pred_sha,data,model,upstream):
    from . import v8_gpt_oss_official_probe as rubric
    from . import v8_gpt_oss_obligation_judge as runner
    from .v8_candidate_depth import labelled_turn_ids
    if sha(data)!=DATASET_SHA256:
        raise ValueError("dataset drift")
    a=load_sealed(pred,pred_sha)
    if a["schema"]!=SCHEMA or a["plan_sha"]!=PLAN_SHA or a["formal_gate"] is not False:
        raise ValueError("prediction identity drift")
    validate(a["rows"],a["usage"])
    ids={r["case_id"] for r in a["rows"]}
    gold={}
    for raw in json.loads(data.read_text()):
        key="case-"+stable(raw["question_id"])[:24]
        if key in ids:
            gold[key]=raw
    if set(gold)!=ids or sum("_abs" in r["question_id"] for r in gold.values())!=6:
        raise ValueError("scoring cohort drift")
    official=rubric.load_prompt(upstream)
    classify,usage=runner.open_classifier(model,MAX_CALLS,lambda row,axis:rubric.build_payload(official,row,axis),case_sensitive=False)
    report=[]
    for r in a["rows"]:
        raw=gold[r["case_id"]]
        abstain="_abs" in raw["question_id"]
        verdict="historical_ready_not_rerun" if r["prior_ready"] else "not_delivered"
        if r["status"] in ("hypothesis","abstain"):
            value=r["answer"] if r["status"]=="hypothesis" else "ABSTAIN"
            try:
                decision,state=classify((raw["question_type"],raw["question"],raw["answer"],value,abstain,None),"official")
                verdict=("correct" if decision else "incorrect") if state=="valid" else "unresolved"
            except ValueError as exc:
                if str(exc) not in ("calibration allowance exceeded","reserved control token"):
                    raise
                verdict="unresolved"
        required,unusable=labelled_turn_ids(raw)
        sent={s[0] for s in r["spans"]}
        cited={s[0] for s in r["cited"]}
        assessable=bool(required) and not unusable and not abstain and not r["prior_ready"]
        report.append({**{k:v for k,v in r.items() if k not in ("answer","spans","cited")},
                       "category":raw["question_type"],"abstain":abstain,"verdict":verdict,
                       "required":len(required) if assessable else None,
                       "sent_hits":len(required&sent) if assessable else None,
                       "sent_source_complete":required<=sent if assessable else None,
                       "cited_hits":len(required&cited) if assessable else None,
                       "cited_source_complete":required<=cited if assessable else None,
                       "literal":int(" ".join(r["answer"].casefold().split())==" ".join(raw["answer"].casefold().split()))
                       if r["status"]=="hypothesis" and isinstance(raw["answer"],str) and not abstain else None})
    blocked=[r for r in report if not r["prior_ready"]]
    return dict(schema=SCHEMA,formal_gate=False,official_benchmark=False,plan_sha=PLAN_SHA,prediction_sha=pred_sha,
                scope="unverified shadow fragment retrieval on blocked cases only; source-hit is not semantic support",
                reader_usage=a["usage"],judge_usage=dict(usage),n=len(blocked),
                verdicts=dict(Counter(r["verdict"] for r in blocked)),
                status=dict(Counter(r["status"] for r in blocked)),
                cases=report)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("generate","score"))
    for name in ("prepared","model","plan","pred","data","upstream","output"):
        p.add_argument("--"+name,type=Path)
    p.add_argument("--pred-sha")
    a=p.parse_args()
    out=generate(a.prepared,a.model,a.plan) if a.command=="generate" else score(a.pred,a.pred_sha,a.data,a.model,a.upstream)
    save(a.output,out)
    print("SHADOW_FRAGMENT_SEAL",a.command,sha(a.output),flush=True)


if __name__=="__main__":
    main()
