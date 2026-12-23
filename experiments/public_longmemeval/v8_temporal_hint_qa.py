"""Label-assisted temporal QA: paired conditional calendar hints, no new retrieval.

Original source intervals, Reader, instruction, 256/48 caps and references are
identical across arms. Hints are conditional on the session timestamp, never
trusted event dates. Source labels select the diagnostic cohort only.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import random

from .public_retrieval import DATASET_SHA256, sha, stable
from .v8_bm25_oracle_qa_probe import load_sealed, save, oracle_spans, reader_dependencies, read_one
from . import v8_oracle_budget_sensitivity as hist
from . import v8_oracle_source_complete_fragment as fragment
from . import v8_shadow_fragment_fallback as frag
from .v8_relative_anchor_audit import relative_hypotheses
from .v8_candidate_depth import _read_selected

SCHEMA = "v8-temporal-hint-qa/1"
INPUT, OUTPUT, N = 256, 48, 11
ARMS = ("original", "conditional")


def project(prepared, data):
    full = hist.project(prepared, data)
    selected = {}
    for raw in json.loads(data.read_text()):
        key = "case-" + stable(raw["question_id"])[:24]
        if key not in full["gold"]:
            continue
        if raw["question_type"] == "temporal-reasoning" and "_abs" not in raw["question_id"]:
            selected[key] = full["gold"][key]
    if len(selected) != N or any(not v for v in selected.values()):
        raise ValueError("fixed temporal cohort drift")
    qa,_,turns = reader_dependencies()
    pins,cases = qa.inputs(prepared)
    if pins != full["pins"]:
        raise ValueError("projection input drift")
    plans = source_preflight(prepared,cases,selected,turns)
    print("TEMPORAL_SOURCE_PREFLIGHT", json.dumps(dict(Counter(
        "source_not_visible" if missing else "source_complete"
        for _,_,_,missing in plans)),sort_keys=True),flush=True)
    return dict(schema=SCHEMA, pins=full["pins"], gold=selected)


def source_membership(ids, source, full_source):
    """Distinguish causal unavailability from malformed source identity."""
    if not ids or len(ids) != len(set(ids)) or not set(ids) <= set(full_source):
        raise ValueError("invalid diagnostic label identity")
    if not set(source) <= set(full_source):
        raise ValueError("visible source identity drift")
    return sorted(set(ids) - set(source))


def source_preflight(prepared, cases, gold, turns):
    # Full records only validate identity against the causal visibility filter.
    # Never dispatch full records or unavailable sources to Reader.
    selected = set(gold)
    full_records = _read_selected(prepared / "corpus.jsonl", selected)
    plans = []
    for q,rec in cases:
        key = q["case_id"]
        if key not in selected:
            continue
        source = turns(rec)
        ids = gold[key]
        missing = source_membership(ids,source,turns(full_records.pop(key)))
        plans.append((q,source,ids,missing))
    if full_records or len(plans) != N or {q["case_id"] for q,_,_,_ in plans} != selected:
        raise ValueError("source preflight cohort drift")
    return plans


def evidence(spans, source, conditional=False):
    result, seen, hint_count = [], set(), 0
    for key,a,b in spans:
        if key in seen or key not in source:
            raise ValueError("invalid source")
        item = source[key]
        if type(a) is not int or type(b) is not int or not 0 <= a < b <= len(item.text):
            raise ValueError("invalid original span")
        seen.add(key)
        role, sep, _ = item.text.partition(": ")
        if not sep or role not in ("user", "assistant"):
            raise ValueError("invalid role")
        raw = item.text[a:b]
        rendered = raw if a == 0 else role + ": " + raw
        row = [len(result)+1, item.occurred_at, rendered]
        if conditional:
            # Analyze full source to preserve lexical context; emit only spans
            # whose whole matched phrase remains visible in this exact packet.
            hints = [[item.text[x:y],d] for x,y,d in relative_hypotheses(
                item.text,item.occurred_at) if a <= x < y <= b]
            if hints:
                row.append({"if_session_day_is_reference": hints})
                hint_count += len(hints)
        result.append(row)
    return result, hint_count


def prompts(q, spans, source, render, count):
    original,_ = evidence(spans,source)
    conditional,hints = evidence(spans,source,True)
    base = render(q["question"],q["question_date"],original)
    if not 0 < count(base) <= INPUT:
        raise ValueError("baseline capacity drift")
    if not hints:
        return base,None,"no_visible_hint",0
    new = render(q["question"],q["question_date"],conditional)
    if not 0 < count(new) <= INPUT:
        return base,None,"hint_over_budget",hints
    return base,new,"paired",hints


def validate(rows, usage):
    if len(rows) != N or len({r["case_id"] for r in rows}) != N:
        raise ValueError("temporal cohort drift")
    total = Counter()
    for r in rows:
        if r["intervention"] not in ("paired","no_visible_hint","hint_over_budget","no_packet","source_not_visible"):
            raise ValueError("invalid intervention")
        for arm in ARMS:
            a = r[arm]
            if (a["calls"] not in (0,1) or bool(a["calls"]) != bool(a["input"])
                    or not 0 <= a["input"] <= INPUT or not 0 <= a["output"] <= OUTPUT
                    or (not a["calls"] and (a["output"] or a["answer"] or a["cited"]))
                    or any(s not in r["spans"] for s in a["cited"])):
                raise ValueError("invalid Reader receipt")
        if r["intervention"] in ("source_not_visible","no_packet"):
            if r["spans"] or r["hints"] or any(r[arm]["calls"] for arm in ARMS):
                raise ValueError("blocked case dispatched")
        if r["intervention"] == "paired":
            if not r["original"]["calls"] or not r["conditional"]["calls"] or not r["hints"]:
                raise ValueError("invalid paired intervention")
        elif r["original"] != r["conditional"]:
            raise ValueError("unchanged arm must reuse baseline")
        for arm in ARMS if r["intervention"] == "paired" else ("original",):
            total.update({k:r[arm][k] for k in ("calls","input","output")})
    if any(total[k] != usage.get(k,0) for k in ("calls","input","output")) or total["calls"] > 2*N:
        raise ValueError("actual meter drift")


def plan_pair(q, source, ids, render, count):
    """Plan identical original intervals for both arms, including overflow fallback."""
    spans = oracle_spans(source,ids)
    try:
        full = frag.packet(q,spans,source)
    except ValueError as exc:
        if str(exc) != "reserved control token in prompt":
            raise
        full = None
    if full is None or count(full)>INPUT:
        spans,full,_ = fragment.select(q["question"],ids,source,lambda s:frag.packet(q,s,source),count)
    if full is None:
        base,new,mode,hints = None,None,"no_packet",0
        spans = []
    else:
        base,new,mode,hints = prompts(q,spans,source,render,count)
        if base != full or {s[0] for s in spans} != set(ids):
            raise ValueError("source-complete original packet drift")
    return spans,base,new,mode,hints


def generate(prepared, model, gold_path, gold_sha):
    qa,_,turns = reader_dependencies()
    gold = load_sealed(gold_path,gold_sha)
    pins,cases = qa.inputs(prepared)
    if gold["schema"] != SCHEMA or gold["pins"] != pins or len(gold["gold"]) != N:
        raise ValueError("projection drift")
    plans = source_preflight(prepared,cases,gold["gold"],turns)
    count,predict,usage = qa.load_reader(model)
    rows = []
    for q,source,ids,missing in plans:
        key = q["case_id"]
        if missing:
            spans,base,new,mode,hints = [],None,None,"source_not_visible",0
        else:
            spans,base,new,mode,hints = plan_pair(q,source,ids,qa.render,count)
        original = read_one(base,spans,count,predict,blocked=mode)
        conditional = read_one(new,spans,count,predict,blocked=mode) if new else dict(original)
        rows.append(dict(case_id=key,spans=spans,hints=hints,intervention=mode,
                         original=original,conditional=conditional))
        print("TEMPORAL_HINT_CASE",len(rows),flush=True)
    validate(rows,usage)
    return dict(schema=SCHEMA,formal_gate=False,gold_sha=gold_sha,usage=dict(usage),rows=rows)


def score(pred,pred_sha,data,model,upstream):
    from . import v8_gpt_oss_official_probe as rubric
    from . import v8_gpt_oss_obligation_judge as runner
    if sha(data)!=DATASET_SHA256:
        raise ValueError("data drift")
    p=load_sealed(pred,pred_sha)
    if p["schema"]!=SCHEMA or p["formal_gate"] is not False:
        raise ValueError("prediction contract drift")
    validate(p["rows"],p["usage"])
    ids={r["case_id"] for r in p["rows"]}
    gold={"case-"+stable(r["question_id"])[:24]:r for r in json.loads(data.read_text())
          if "case-"+stable(r["question_id"])[:24] in ids}
    if set(gold)!=ids or any(r["question_type"]!="temporal-reasoning" or "_abs" in r["question_id"] for r in gold.values()):
        raise ValueError("scoring cohort drift")
    official=rubric.load_prompt(upstream)
    classify,usage=runner.open_classifier(model,2*N,lambda row,axis:rubric.build_payload(official,row,axis),case_sensitive=False)
    report=[]
    for r in p["rows"]:
        raw=gold[r["case_id"]]
        pair={}
        for arm in ARMS:
            a=r[arm]
            if arm=="conditional" and r["intervention"]!="paired":
                pair[arm]=dict(pair["original"])
                continue
            verdict="not_delivered"
            if a["status"] in ("hypothesis","abstain"):
                value=a["answer"] if a["status"]=="hypothesis" else "ABSTAIN"
                try:
                    yes,state=classify((raw["question_type"],raw["question"],raw["answer"],value,False,None),"official")
                    verdict=("correct" if yes else "incorrect") if state=="valid" else "unresolved"
                except ValueError as exc:
                    if str(exc) not in ("calibration allowance exceeded","reserved control token"):
                        raise
                    verdict="unresolved"
            pair[arm]={k:a[k] for k in ("status","input","output","calls","ms")}
            pair[arm].update(verdict=verdict,cited_sources=len(a["cited"]),
                             cited_all=bool(r["spans"]) and set(tuple(x) for x in a["cited"])==set(tuple(x) for x in r["spans"]))
        report.append(dict(case_id=r["case_id"],intervention=r["intervention"],hints=r["hints"],arms=pair))
    changes=[int(r["arms"]["conditional"]["verdict"]=="correct")-int(r["arms"]["original"]["verdict"]=="correct") for r in report]
    rng=random.Random(20261223)
    samples=sorted(sum(rng.choices(changes,k=N))/N for _ in range(20000))
    summary={}
    for arm in ARMS:
        a=[r["arms"][arm] for r in report]
        correct=sum(r["verdict"]=="correct" for r in a)
        tokens=sum(r["input"]+r["output"] for r in a)
        summary[arm]=dict(correct=correct,n=N,tokens=tokens,tokens_per_correct=tokens/correct if correct else None,
                          verdicts=dict(Counter(r["verdict"] for r in a)),p95_reader_ms=sorted(r["ms"] for r in a)[-1],
                          cited_all=sum(r["cited_all"] for r in a))
    return dict(schema=SCHEMA,formal_gate=False,scope="label-assisted source-complete 11 answerable temporal dev cases; no abstention cohort; conditional hints not verified event dates",prediction_sha=pred_sha,
                actual_reader_usage=p["usage"],judge_usage=dict(usage),summary=summary,
                interventions=dict(Counter(r["intervention"] for r in report)),repairs=changes.count(1),regressions=changes.count(-1),
                exploratory_paired_95_ci=[samples[500],samples[19499]],cases=report)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("project","generate","score"))
    for name in ("prepared","data","model","gold","pred","upstream","output"):
        p.add_argument("--"+name,type=Path)
    p.add_argument("--gold-sha")
    p.add_argument("--pred-sha")
    a=p.parse_args()
    out=(project(a.prepared,a.data) if a.command=="project" else
         generate(a.prepared,a.model,a.gold,a.gold_sha) if a.command=="generate" else
         score(a.pred,a.pred_sha,a.data,a.model,a.upstream))
    save(a.output,out)
    print("TEMPORAL_HINT_SEAL",a.command,sha(a.output),flush=True)


if __name__=="__main__":
    main()
