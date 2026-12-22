"""Label-assisted, source-complete *fragment* capacity and QA diagnostic.

Only the frozen 30 former full-turn oracle overflow cases are generated.
Source labels are a diagnostic intervention, never a deployment policy.
No answer text or evaluation type is available to selection. Source coverage
does not establish semantic completeness. A bounded beam is not an oracle
upper bound. All actual Reader prompts obey the original 256/48 caps.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
from .public_retrieval import DATASET_SHA256, sha, stable
from .v8_bm25_oracle_qa_probe import (
    load_sealed, save, oracle_spans, reader_dependencies, read_one, validate_meter,
)
from . import v8_oracle_budget_sensitivity as hist
from . import v8_shadow_fragment_fallback as frag

SCHEMA = "v8-oracle-source-complete-fragment/1"
INPUT, OUTPUT, MAX_CALLS = 256, 48, 30
BEAM, OPTIONS, SCAN_CAP = 12, 4, 2048


def source_options(question, key, text):
    """Bounded original-interval choices, including the shortest alternative."""
    q = frag.keywords(question)
    intervals = frag.intervals(text)
    if not intervals:
        return []
    ranked = []
    for a, b in intervals:
        hit = len(q & frag.keywords(text[a:b]))
        ranked.append((-hit, b-a, a, b))
    ranked.sort()
    short = min(ranked, key=lambda x: (x[1], x[0], x[2], x[3]))
    chosen = ranked[:OPTIONS-1]
    if short not in chosen:
        chosen.append(short)
    return [([key, a, b], -neg) for neg, _, a, b in chosen]


def select(question, ids, source, render, count):
    """One exact original interval per necessary source; never drop a source.

    Retain a small quality beam and a low-cost beam to avoid exhausting the
    budget before considering later sources. Score sums per-source overlap,
    rather than global novel words. Pruning is heuristic, not exhaustive.
    """
    if not ids or len(ids) != len(set(ids)) or not set(ids) <= set(source):
        raise ValueError("invalid diagnostic sources")
    ids = sorted(ids, key=lambda k: (source[k].occurred_at, k))
    beam = [([], 0, 0, None)]
    scans = 0
    for key in ids:
        options = source_options(question, key, source[key].text)
        candidates = []
        for spans, score, _, _ in beam:
            for span, gain in options:
                trial = spans + [span]
                if scans >= SCAN_CAP:
                    return [], None, scans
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
                if n <= INPUT:
                    candidates.append((trial, score+gain, n, prompt))
        if not candidates:
            return [], None, scans
        quality = sorted(candidates, key=lambda x: (-x[1], x[2], x[0]))
        cheap = sorted(candidates, key=lambda x: (x[2], -x[1], x[0]))
        beam = quality[:BEAM//2]
        for c in cheap:
            if len(beam) == BEAM:
                break
            if c not in beam:
                beam.append(c)
    spans, _, n, prompt = min(beam, key=lambda x: (-x[1], x[2], x[0]))
    if set(s[0] for s in spans) != set(ids) or count(prompt) != n or n > INPUT:
        raise ValueError("source-complete packet drift")
    return spans, prompt, scans


def validate(rows, usage):
    validate_meter(rows, usage)
    if {r["case_id"] for r in rows if r["capacity"]=="previous_fit"} != hist.PREVIOUS_FIT:
        raise ValueError("previous fit cohort drift")
    if {r["case_id"] for r in rows if r["capacity"] in ("fit512","fit1024","over1024")} != hist.PREVIOUS_OVER:
        raise ValueError("previous overflow cohort drift")
    if usage.get("calls",0)>MAX_CALLS:
        raise ValueError("Reader call cap")
    for r in rows:
        eligible = r["case_id"] in hist.PREVIOUS_OVER
        if (hist.classify_capacity(r["full_input"]) != r["capacity"]
                or not 0 <= r["scans"] <= SCAN_CAP
                or bool(r["calls"]) != bool(r["spans"])
                or (r["calls"] and not eligible)
                or len({s[0] for s in r["spans"]}) != len(r["spans"])
                or (r["calls"] and len(r["spans"]) != r["source_count"])
                or any(c not in r["spans"] for c in r["cited"])):
            raise ValueError("invalid fragment receipt")


def generate(prepared, model, gold_path, gold_sha):
    qa, _, turns = reader_dependencies()
    gold = load_sealed(gold_path, gold_sha)
    pins, cases = qa.inputs(prepared)
    if (gold["schema"] != hist.SCHEMA or gold["pins"] != pins
            or set(gold["gold"]) != {q["case_id"] for q,_ in cases}):
        raise ValueError("source projection drift")
    count, predict, usage = qa.load_reader(model)
    plans = []
    for q, rec in cases:
        key = q["case_id"]
        source, ids = turns(rec), gold["gold"][key]
        full = None
        if ids and set(ids) <= set(source):
            try:
                full = qa.packet_text(q["question"], q["question_date"],
                                      oracle_spans(source, ids), source)
            except ValueError as exc:
                if str(exc) != "reserved control token in prompt":
                    raise
        n = count(full) if full is not None else None
        plans.append((q, source, ids, n, hist.classify_capacity(n)))
    if ({q["case_id"] for q,_,_,_,c in plans if c=="previous_fit"} != hist.PREVIOUS_FIT
            or {q["case_id"] for q,_,_,_,c in plans if c in ("fit512","fit1024","over1024")} != hist.PREVIOUS_OVER):
        raise ValueError("historical capacity cohort drift")
    rows = []
    for q, source, ids, n, capacity in plans:
        key = q["case_id"]
        spans, prompt, scans = [], None, 0
        if key in hist.PREVIOUS_OVER:
            spans, prompt, scans = select(q["question"], ids, source,
                                         lambda s: frag.packet(q,s,source), count)
        if prompt is not None and usage["calls"] >= MAX_CALLS:
            raise ValueError("Reader call cap")
        result = read_one(prompt, spans, count, predict,
                          blocked="fragment_no_fit" if key in hist.PREVIOUS_OVER else "not_in_cohort")
        rows.append(dict(case_id=key, full_input=n, capacity=capacity,
                         source_count=len(ids), spans=spans, scans=scans, **result))
        print("ORACLE_FRAGMENT_CASE", len(rows), flush=True)
    validate(rows,usage)
    return dict(schema=SCHEMA,formal_gate=False,gold_sha=gold_sha,usage=dict(usage),rows=rows)


def score(pred, pred_sha, data, model, upstream):
    from . import v8_gpt_oss_official_probe as rubric
    from . import v8_gpt_oss_obligation_judge as runner
    from .v8_candidate_depth import labelled_turn_ids
    if sha(data)!=DATASET_SHA256:
        raise ValueError("dataset drift")
    a=load_sealed(pred,pred_sha)
    if a["schema"]!=SCHEMA or a["formal_gate"] is not False:
        raise ValueError("prediction identity drift")
    validate(a["rows"],a["usage"])
    ids={r["case_id"] for r in a["rows"]}
    gold={}
    for raw in json.loads(data.read_text()):
        key="case-"+stable(raw["question_id"])[:24]
        if key in ids:
            gold[key]=raw
    if set(gold)!=ids:
        raise ValueError("evaluator cohort drift")
    official=rubric.load_prompt(upstream)
    classify, usage=runner.open_classifier(model,MAX_CALLS,
        lambda row,axis: rubric.build_payload(official,row,axis),case_sensitive=False)
    report=[]
    for r in a["rows"]:
        raw=gold[r["case_id"]]
        abstain="_abs" in raw["question_id"]
        eligible=r["case_id"] in hist.PREVIOUS_OVER
        required,unusable=labelled_turn_ids(raw)
        sent={s[0] for s in r["spans"]}
        cited={s[0] for s in r["cited"]}
        if eligible and (abstain or unusable or not required or len(required)!=r["source_count"]
                         or (r["calls"] and sent!=required)):
            raise ValueError("diagnostic source identity drift")
        verdict="not_delivered" if eligible else "not_in_cohort"
        if r["status"] in ("hypothesis","abstain"):
            value=r["answer"] if r["status"]=="hypothesis" else "ABSTAIN"
            try:
                decision,state=classify((raw["question_type"],raw["question"],raw["answer"],value,abstain,None),"official")
                verdict=("correct" if decision else "incorrect") if state=="valid" else "unresolved"
            except ValueError as exc:
                if str(exc) not in ("calibration allowance exceeded","reserved control token"):
                    raise
                verdict="unresolved"
        report.append({**{k:v for k,v in r.items() if k not in ("answer","spans","cited")},
                       "category":raw["question_type"],"eligible":eligible,"verdict":verdict,
                       "sent_source_complete":sent==required if eligible else None,
                       "cited_source_complete":cited==required if eligible else None,
                       "literal":int(" ".join(r["answer"].casefold().split())==" ".join(raw["answer"].casefold().split()))
                       if r["status"]=="hypothesis" and isinstance(raw["answer"],str) else None})
    cohort=[r for r in report if r["eligible"]]
    return dict(schema=SCHEMA,formal_gate=False,official_benchmark=False,
                scope="label-assisted source fragments; source coverage not semantic completeness",
                prediction_sha=pred_sha,n=len(cohort),sent=sum(r["calls"] for r in cohort),
                verdicts=dict(Counter(r["verdict"] for r in cohort)),
                reader_usage=a["usage"],judge_usage=dict(usage),cases=report)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("generate","score"))
    for name in ("prepared","data","model","gold","pred","upstream","output"):
        p.add_argument("--"+name,type=Path)
    p.add_argument("--gold-sha")
    p.add_argument("--pred-sha")
    a=p.parse_args()
    out=(generate(a.prepared,a.model,a.gold,a.gold_sha) if a.command=="generate" else
         score(a.pred,a.pred_sha,a.data,a.model,a.upstream))
    save(a.output,out)
    print("ORACLE_FRAGMENT_SEAL",a.command,sha(a.output),flush=True)


if __name__=="__main__":
    main()
