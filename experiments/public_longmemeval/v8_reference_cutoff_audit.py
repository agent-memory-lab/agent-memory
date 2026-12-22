"""Development-only audit of benchmark calendar vs causal visibility.

Question reference date is not a trusted knowledge-time cutoff. All-history
and same-day arms are diagnostic only and never enable future production data.
"""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path

from .public_retrieval import DATASET_SHA256, blind_sessions, sha, stable
from .v8_candidate_depth import MAX_CHARS, _read_selected, labelled_turn_ids, ranked_turns
from .v8_preflight import PROTOCOL_DIR, verify_protocol

SCHEMA="v8-reference-cutoff-audit/1"
ARMS=("strict_timestamp","same_calendar_day","all_history")


def classify(record,question_date):
    blind_sessions(record)
    cutoff=datetime.fromisoformat(question_date)
    if cutoff.utcoffset() is None:
        raise ValueError("missing question offset")
    visible={arm:[] for arm in ARMS}
    relations={}
    for session in record["sessions"]:
        when=datetime.fromisoformat(session["occurred_at"])
        if when.utcoffset() is None:
            raise ValueError("missing source offset")
        # These are encoded benchmark wall clocks, not verified event times.
        if when.utcoffset()!=cutoff.utcoffset():
            raise ValueError("mixed benchmark offsets")
        relation=("strict" if when<=cutoff else
                  "later_same_day" if when.date()==cutoff.date() else "later_day")
        visible["all_history"].append(session)
        if relation!="later_day":
            visible["same_calendar_day"].append(session)
        if relation=="strict":
            visible["strict_timestamp"].append(session)
        for i,_ in enumerate(session["turns"]):
            key=f"{session['source_id']}.t{i:04d}"
            if key in relations:
                raise ValueError("duplicate occurrence")
            relations[key]=relation
    return {k:{"case_id":record["case_id"],"sessions":v} for k,v in visible.items()},relations


def freeze(prepared):
    pins=verify_protocol(PROTOCOL_DIR)["artifacts"]
    names=("development.case-ids.json","queries.jsonl","corpus.jsonl")
    for n in names:
        if sha(prepared/n)!=pins[n]:
            raise ValueError("frozen input drift: "+n)
    ids=set(json.loads((prepared/names[0]).read_text()))
    if len(ids)!=50:
        raise ValueError("development cohort drift")
    queries=_read_selected(prepared/names[1],ids)
    records=_read_selected(prepared/names[2],ids)
    rows=[]
    for key in sorted(ids):
        q=queries[key]
        if set(q)!={"case_id","question","question_date"}:
            raise ValueError("unexpected question metadata")
        arms,relations=classify(records[key],q["question_date"])
        rank={arm:ranked_turns(q["question"],rec) for arm,rec in arms.items()}
        rows.append({"case_id":key,"relations":relations,"rank":rank})
    return {"schema":SCHEMA,"inputs":{n:pins[n] for n in names},"rows":rows}


def evaluate(row,required):
    relations=row["relations"]
    counts=Counter(relations.get(k,"missing") for k in required)
    out={"required":len(required),"required_by_relation":dict(counts),"arms":{}}
    for arm in ARMS:
        rank=row["rank"][arm]
        visible={"strict"} if arm=="strict_timestamp" else (
            {"strict","later_same_day"} if arm=="same_calendar_day" else {"strict","later_same_day","later_day"})
        v={k for k in required if relations.get(k) in visible}
        pools={str(d):{k for k,n in rank[:d] if n<=MAX_CHARS} for d in (8,64)}
        out["arms"][arm]={"visible":len(v),"complete_visible":v==required,
                          "hit8":len(required&pools["8"]),"complete8":required<=pools["8"],
                          "hit64":len(required&pools["64"]),"complete64":required<=pools["64"]}
    return out


def summarize(rows):
    return {"questions":len(rows),"required":sum(r["required"] for r in rows),
            "required_by_relation":{k:sum(r["required_by_relation"].get(k,0) for r in rows)
                                    for k in ("strict","later_same_day","later_day","missing")},
            "cases_later_same_day":sum(r["required_by_relation"].get("later_same_day",0)>0 for r in rows),
            "cases_later_day":sum(r["required_by_relation"].get("later_day",0)>0 for r in rows),
            "arms":{arm:{k:sum(r["arms"][arm][k] for r in rows)
                         for k in ("visible","complete_visible","hit8","complete8","hit64","complete64")}
                    for arm in ARMS}}


def score(prepared,frozen,expected_sha,data):
    if sha(frozen)!=expected_sha:
        raise ValueError("frozen digest drift")
    artifact=json.loads(frozen.read_text())
    if artifact!=freeze(prepared):
        raise ValueError("blind replay drift")
    if sha(data)!=DATASET_SHA256:
        raise ValueError("evaluator digest drift")
    mapped={r["case_id"]:r for r in artifact["rows"]}
    report=[]
    for raw in json.loads(data.read_text()):
        key="case-"+stable(raw["question_id"])[:24]
        if key not in mapped:
            continue
        row=mapped.pop(key)
        required,unusable=labelled_turn_ids(raw)
        if "_abs" in raw["question_id"] or unusable or not required:
            continue
        report.append({"case_id":key,"category":raw["question_type"],**evaluate(row,required)})
    if mapped:
        raise ValueError("incomplete evaluator cohort")
    return {"schema":SCHEMA,"frozen_sha256":expected_sha,"summary":summarize(report),
            "temporal":summarize([r for r in report if r["category"]=="temporal-reasoning"]),
            "cases":report,"model_calls":0,"qa_accuracy":None,"formal_gate":False,
            "scope":"visibility and retrieval diagnostics only; same-day and all-history not causal or production"}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("freeze","score"))
    for name in ("prepared","frozen","data","output"):
        p.add_argument("--"+name,type=Path)
    p.add_argument("--frozen-sha256")
    a=p.parse_args()
    result=freeze(a.prepared) if a.command=="freeze" else score(a.prepared,a.frozen,a.frozen_sha256,a.data)
    with a.output.open("x",encoding="utf-8") as f:
        json.dump(result,f,ensure_ascii=False,allow_nan=False)
    print(sha(a.output))


if __name__=="__main__":
    main()
