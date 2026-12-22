"""Development-only audit of premature lexical-coverage saturation.

Replay the old fragment selector, then admit at most one extra source whose
query terms are already covered. Keep original spans, exact Reader tokenizer,
candidate pool, 256-token cap, and four-source limit. No generation; freeze
before examining labels. This is source coverage, not semantic sufficiency.
"""
import argparse
import json
import math
from pathlib import Path

from . import v8_shadow_fragment_fallback as old
from .public_retrieval import DATASET_SHA256, sha, stable
from .v8_bm25_oracle_qa_probe import load_sealed, save, reader_dependencies

SCHEMA = "v8-fragment-saturation-audit/1"


def extension(question, ids, source, spans, render, count):
    if len(ids) > 8 or len(set(ids)) != len(ids) or not set(ids) <= set(source):
        raise ValueError("invalid candidate pool")
    if len(spans) > 4 or len({s[0] for s in spans}) != len(spans):
        raise ValueError("invalid baseline spans")
    if any(k not in ids or not 0 <= a < b <= len(source[k].text)
           for k, a, b in spans):
        raise ValueError("invalid baseline coordinate")
    if not spans or len(spans) == 4:
        return list(spans), [], 0
    q = old.keywords(question)
    covered = set().union(*(old.keywords(source[k].text[a:b]) & q
                            for k, a, b in spans))
    chosen = {s[0] for s in spans}
    docs = [old.keywords(source[k].text) for k in ids]
    weights = {t: math.log(1 + (len(ids)-sum(t in d for d in docs)+.5)
                          / (sum(t in d for d in docs)+.5)) for t in q}
    baseline_count = count(render(spans))
    if type(baseline_count) is not int or not 0 < baseline_count <= old.INPUT:
        raise ValueError("invalid baseline tokenizer count")
    feasible, scans = [], 0
    for rank, k in enumerate(ids):
        if k in chosen:
            continue
        choices = []
        text = source[k].text
        for a,b in old.intervals(text):
            hit = q & old.keywords(text[a:b])
            if hit:
                val = sum(weights[t] for t in sorted(hit))
                choices.append((-val,b-a,a,b,hit))
        # Same per-source top-four pool as the historical selector.
        for neg,_,a,b,hit in sorted(choices, key=lambda x:x[:4])[:4]:
            if not hit <= covered:
                continue
            trial = sorted(list(spans)+[[k,a,b]],
                           key=lambda v:(source[v[0]].occurred_at,v[0],v[1]))
            try:
                n = count(render(trial))
            except ValueError as exc:
                if str(exc) != "reserved control token in prompt":
                    raise
                continue
            scans += 1
            if type(n) is not int or n <= 0:
                raise ValueError("invalid tokenizer count")
            if n <= old.INPUT:
                feasible.append((neg/max(1,n-baseline_count),neg,n,rank,a,b,k,trial))
    if scans > 32:
        raise ValueError("extension scan bound")
    best = min(feasible, key=lambda x:x[:7])[7] if feasible else list(spans)
    return best, sorted({x[6] for x in feasible}), scans


def freeze(prepared, model, plan_path):
    qa, diag, turns = reader_dependencies()
    plan = load_sealed(plan_path, old.PLAN_SHA)
    pins,cases = qa.inputs(prepared)
    if (plan["schema"] != diag.SCHEMA or plan["inputs"] != pins
            or plan["reader_revision"] != qa.READER_REV
            or plan["packer_sha"] != qa.PACKER_SHA or len(cases) != 50
            or len(plan["rows"]) != 50):
        raise ValueError("baseline identity drift")
    count, _, usage = qa.load_reader(model)
    rows = []
    for (q,rec),p in zip(cases,plan["rows"],strict=True):
        if p["case_id"] != q["case_id"] or p["ids"] != diag.ids_for(q,rec):
            raise ValueError("candidate drift")
        if p["spans"]:
            continue
        source = turns(rec)
        render = lambda s: old.packet(q,s,source)
        base,prompt,scans = old.select_spans(q["question"],p["ids"],source,render,count)
        ext,options,extra_scans = extension(q["question"],p["ids"],source,base,render,count)
        n = count(prompt) if prompt is not None else 0
        m = count(render(ext)) if ext else 0
        if not 0 <= n <= old.INPUT or not 0 <= m <= old.INPUT:
            raise ValueError("budget drift")
        rows.append(dict(case_id=q["case_id"], ids=p["ids"],
                         base=base, extension=ext, feasible_sources=options,
                         base_input=n, extension_input=m,
                         base_scans=scans, extension_scans=extra_scans))
    if (len(rows)!=30 or len({r["case_id"] for r in rows})!=30
            or sum(bool(r["base"]) for r in rows)!=29
            or sum(r["base_input"] for r in rows)!=6728
            or any(usage.get(k,0) for k in ("calls","input","output"))):
        raise ValueError("historical fallback reproduction or zero-call gate")
    return dict(schema=SCHEMA,plan_sha=old.PLAN_SHA,reader_revision=qa.READER_REV,
                model_calls=0,rows=rows)


def score(frozen, digest, data):
    from .v8_candidate_depth import labelled_turn_ids
    if sha(data)!=DATASET_SHA256:
        raise ValueError("dataset drift")
    x=load_sealed(frozen,digest)
    if x["schema"]!=SCHEMA or x["plan_sha"]!=old.PLAN_SHA or x["model_calls"]!=0:
        raise ValueError("frozen identity drift")
    rows=x["rows"]
    ids={r["case_id"] for r in rows}
    if len(rows)!=30 or len(ids)!=30:
        raise ValueError("cohort drift")
    gold={}
    for raw in json.loads(data.read_text()):
        key="case-"+stable(raw["question_id"])[:24]
        if key in ids:
            gold[key]=raw
    if set(gold)!=ids or sum("_abs" in r["question_id"] for r in gold.values())!=2:
        raise ValueError("scoring cohort drift")
    results=[]
    for r in rows:
        base={s[0] for s in r["base"]}
        ext={s[0] for s in r["extension"]}
        options=set(r["feasible_sources"])
        if (not {tuple(s) for s in r["base"]}<={tuple(s) for s in r["extension"]}
                or not base<=ext<=set(r["ids"]) or not ext-base<=options
                or len(ext)>4 or len(ext-base)>1 or options&base
                or not options<=set(r["ids"]) or not 0<=r["extension_input"]<=256):
            raise ValueError("invalid frozen extension")
        raw=gold[r["case_id"]]
        required,unusable=labelled_turn_ids(raw)
        assessable=bool(required) and not unusable and "_abs" not in raw["question_id"]
        results.append(dict(case_id=r["case_id"], category=raw["question_type"],
            assessable=assessable, extension_added=bool(ext-base),
            feasible_source_count=len(options),
            required=len(required) if assessable else None,
            base_hits=len(required&base) if assessable else None,
            extension_hits=len(required&ext) if assessable else None,
            any_missing_source_feasible=bool((required-base)&options) if assessable else None,
            base_input=r["base_input"],extension_input=r["extension_input"],
            base_scans=r["base_scans"],extension_scans=r["extension_scans"]))
    valid=[r for r in results if r["assessable"]]
    if (len(valid)!=28 or sum(r["required"] for r in valid)!=53
            or sum(r["base_hits"] for r in valid)!=13
            or sum(r["base_hits"]==r["required"] for r in valid)!=4):
        raise ValueError("historical source metrics drift")
    return dict(schema=SCHEMA,formal_gate=False,qa_accuracy=None,model_calls=0,
        frozen_sha=digest,assessable=len(valid),
        added=sum(r["extension_added"] for r in results),
        any_missing_source_feasible=sum(r["any_missing_source_feasible"] for r in valid),
        base_hits=sum(r["base_hits"] for r in valid),
        extension_hits=sum(r["extension_hits"] for r in valid),
        base_complete=sum(r["base_hits"]==r["required"] for r in valid),
        extension_complete=sum(r["extension_hits"]==r["required"] for r in valid),
        base_input=sum(r["base_input"] for r in results),
        extension_input=sum(r["extension_input"] for r in results),cases=results)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("freeze","score"))
    for name in ("prepared","model","plan","frozen","data","output"):
        p.add_argument("--"+name,type=Path)
    p.add_argument("--frozen-sha")
    a=p.parse_args()
    result=freeze(a.prepared,a.model,a.plan) if a.command=="freeze" else score(a.frozen,a.frozen_sha,a.data)
    save(a.output,result)
    print("FRAGMENT_SATURATION_SEAL",a.command,sha(a.output),flush=True)


if __name__=="__main__":
    main()
