"""R12-R3 independent audit of completed paired redacted logs, no generation."""
import argparse
import ast
from collections import Counter
import json
import math
from pathlib import Path
import re

from . import v8_shared_shard as shards
from . import v8_source_support_triage as prior

MAPPING = {"control":"control","guided":"protected"}
STATUSES = ("answer_over_budget","no_plan","over_budget_or_scope","invalid","valid")
SEAL = re.compile(r"(?:^|\s)PROTECTED_QA_(PREDICTIONS|REPLAY_VERIFIED) ([01]) ([0-9a-f]{64}) (\{.*\})\s*$")
BATCH = re.compile(r"(?:^|\s)PROTECTED_QA_BATCH ([01]) ([0-9a-f]{64}) (\d+)\s*$")
need = prior.need
meters = prior.meters


def usage(row):
    """Reuse the P3 answer/support contracts, independently add R2 review cost."""
    need(row["experiment"]=="R12-R3" and row["arm_mapping"]==MAPPING)
    status = row["relation_status"]
    need(status in STATUSES)
    relation = meters(row["relation_usage"],1,1024,64)
    need(relation["calls"]==int(status in ("valid","invalid")))
    n,u = row["classified_sources"],row["unreviewed_sources"]
    need(type(n) is int and type(u) is int and 0<=n<=8 and 0<=u and n+u<=64
         and (n>0)==(status=="valid"))
    need(type(row["packet_changed"]) is bool and
         (not row["packet_changed"] or status=="valid"))
    need(prior.elapsed(row["decision_ms"])>=prior.elapsed(row["review_ms"])
         and prior.elapsed(row["packing_ms"])<=row["decision_ms"])
    actual = meters(row["physical_reader"],4,1024,64)
    remainder = {k:actual[k]-relation[k] for k in prior.METERS}
    old_row = dict(row,physical_reader=remainder)
    base,floor,gross = prior.check_row(old_row)
    need(base+relation==actual)
    plan = meters(row["planner_usage"],1,512,64)
    for name in prior.ARMS:
        a = row["arms"][name]
        reader = meters(a["reader_usage"] or dict.fromkeys(prior.METERS,0),1,512,64)
        expected = reader+plan+relation if name=="guided" else reader
        need(meters(a["logical_reader_usage"],3,1024,64)==expected)
    if not row["packet_changed"]:
        a,b = (row["arms"][name] for name in prior.ARMS)
        for k in ("prompt_sha256","response_sha256","reader_usage","proposal_status",
                  "packed_hits","cited_hits","strict","supported_correct"):
            need(a[k]==b[k])
    return actual,floor,gross


def part(log,cohort,shard):
    rows,results,seals,batches=[],[],{},[]
    for line in log.splitlines():
        if m:=prior.LINE.search(line):
            kind,raw=m.groups()
            (rows if kind=="VERDICT" else results).append(json.loads(raw))
        if m:=SEAL.search(line):
            kind,s,digest,used=m.groups()
            need(kind not in seals)
            seals[kind]=(int(s),digest,ast.literal_eval(used))
        if m:=BATCH.search(line):
            s,digest,n=m.groups()
            batches.append((int(s),digest,int(n)))
    need(len(results)==len(batches)==1 and set(seals)=={"PREDICTIONS","REPLAY_VERIFIED"})
    s,d,u=seals["PREDICTIONS"]
    result=results[0]
    need(seals["REPLAY_VERIFIED"]==(s,d,u) and s==shard==result["shard"]==batches[0][0]
         and result["prediction_sha"]==d and result["cohort_sha"]==shards.cohort_digest(cohort)
         and result["n"]==len(rows)==25
         and tuple(r["case_id"] for r in rows)==shards.partition(cohort,shard)
         and result["formal_gate"] is False and result["qa_accuracy"] is None
         and result["actual_cost"] is None)
    actual,floor,gross=Counter(),Counter(),Counter()
    for r in rows:
        a,b,c=usage(r)
        actual.update(a);floor.update(b);gross.update(c)
    need(actual==meters(u,100,1024,64)==meters(result["reader_usage"],100,1024,64))
    judge=meters(result["judge_usage"],150,768,256)
    need(all(floor[k]<=judge[k]<=gross[k] for k in prior.METERS))
    need(type(result["distinct_judge_requests"]) is int and
         judge["calls"]<=result["distinct_judge_requests"]==batches[0][2]<=150)
    need(result["arms"]=={n:prior.arm_summary(rows,n) for n in prior.ARMS})
    p=prior.paired(rows,"strict")
    need(result["paired"]=={k:p[k] for k in ("repaired","regressed")})
    return rows,result


def audit(logs,cohort):
    need(len(logs)==2)
    parts=[part(log,cohort,s) for s,log in enumerate(logs)]
    rows=[r for p,_ in parts for r in p]
    need(len({r["case_id"] for r in rows})==50 and sum(r["abstain"] for r in rows)==6
         and sum(r["required"] for r in rows)==79)
    answerable=[r for r in rows if not r["abstain"]]
    result=dict(formal_gate=False,qa_accuracy=None,actual_cost=None,
                arm_mapping=MAPPING,strict=prior.paired(rows,"strict"),
                supported_correct=prior.paired(answerable,"supported"),
                relation_status=dict(Counter(r["relation_status"] for r in rows)),
                changed=sum(r["packet_changed"] for r in rows),
                classified_sources=sum(r["classified_sources"] for r in rows),
                unreviewed_sources=sum(r["unreviewed_sources"] for r in rows),
                shard_receipts=[r for _,r in parts],arms={})
    quantiles=lambda v:{str(q):sorted(v)[math.ceil(q*len(v))-1] for q in (.5,.95)}
    result["decision_ms"]=quantiles([r["decision_ms"] for r in rows])
    result["review_ms"]=quantiles([r["review_ms"] for r in rows])
    for n in prior.ARMS:
        stats=prior.arm_summary(rows,n)
        stats["coverage"]={k:dict(turns=sum(r["arms"][n][k+"_hits"] for r in answerable),
                            complete=sum(r["arms"][n][k+"_hits"]==r["required"] for r in answerable))
                           for k in ("ranked","packed","cited")}
        stats["views"]={v:dict(Counter(prior.verdict(r["arms"][n],v) for r in rows))
                        for v in prior.VIEWS}
        for field in ("logical_reader_usage","logical_judge_usage"):
            total=Counter()
            for r in rows:
                total.update(r["arms"][n][field])
            stats[field]={k:total[k] for k in prior.METERS}
        stats["reader_only_ms"]=quantiles([(r["arms"][n]["reader_usage"] or {"ms":0})["ms"]
                                           for r in rows])
        result["arms"][MAPPING[n]]=stats
    result["paired_cases"]=[dict(case_id=r["case_id"],category=r["category"],
        relation_status=r["relation_status"],packet_changed=r["packet_changed"],
        strict=[r["arms"][n]["strict"] for n in prior.ARMS],
        supported=[r["arms"][n]["supported_correct"] for n in prior.ARMS],
        packed=[r["arms"][n]["packed_hits"] for n in prior.ARMS])
        for r in rows]
    return result


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("shard0",type=Path)
    p.add_argument("shard1",type=Path)
    a=p.parse_args()
    print(json.dumps(audit([a.shard0.read_text(),a.shard1.read_text()],
                           shards.official_cohort()),sort_keys=True))
