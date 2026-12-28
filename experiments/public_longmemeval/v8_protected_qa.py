"""R12-R3: fresh matched protected-exchange QA, sealed and replayed.

Only fixed development questions. The scoring adapter reuses P3's independent
two-view judge; its historical 'guided' arm is explicitly R2 protected here.
Raw predictions and relation receipts stay private on the runner.
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path

from . import v8_active_qa as qa
from . import v8_matched_qa as matched
from . import v8_protected_review as review
from . import v8_reader_oracle_qa as private
from . import v8_shared_shard as shards
from . import v8_source_support_capture as capture
from . import v8_source_support_export as export
from . import v8_source_support_batch as batch
from . import v8_source_support_probe as support
from . import v8_active_score as original

LIMIT = 4 * shards.SIZE
PINS = dict(matched.PINS, schema="v8-protected-qa/1", call_limit=LIMIT,
            answer_limit=review.ANSWER_LIMIT, review_limit=review.REVIEW_LIMIT,
            review_sources=review.MAX_SOURCES, review_premises=review.MAX_PREMISES,
            judge_arm_mapping={"control":"control","guided":"protected"},
            formal_gate=False,delivery_authorized=False)
need = matched.require


def untimed(value):
    """Only timings may vary during deterministic replay."""
    if isinstance(value,dict):
        result = {}
        for k,v in value.items():
            if k in ("ms","packing_ms","decision_ms"):
                need(matched.number(v))
            else:
                result[k] = untimed(v)
        return result
    if isinstance(value,(tuple,list)):
        return [untimed(v) for v in value]
    return value


def replay_case(query,record,row,count,*,reverse=False):
    """Replay the recorded adapter outputs only, verifying exact request order.

    This cannot establish model accuracy; it prevents scoring a different
    source packet or silently replaying additional model work.
    """
    queue = []
    def add(raw,receipt,digest):
        need(type(raw) is str and type(receipt["calls"]) is int and receipt["calls"]==1
             and type(receipt["input"]) is int and 0<receipt["input"]<=qa.INPUT
             and type(receipt["output"]) is int and 0<=receipt["output"]<=qa.OUTPUT
             and type(digest) is str and len(digest)==64 and matched.number(receipt["ms"]))
        queue.append((raw,receipt,digest))
    for raw,rec in ((row["planner_raw"],row["planner"]),
                    (row["decision"]["review_raw"],row["decision"]["receipt"])):
        if rec["calls"]:
            add(raw,rec,rec["prompt_sha256"])
        else:
            need(raw is None and capture.meter(rec)==dict(calls=0,input=0,output=0))
    seen = set()
    for name in (("protected","control") if reverse else ("control","protected")):
        a = row["arms"][name]
        seal = a["sealed"]
        if seal is None:
            need(a["receipt"] is None and a["seal_sha"] is None)
            continue
        d = seal["prompt_sha256"]
        if d not in seen:
            seen.add(d)
            add(seal["raw"],a["receipt"],d)
    used = Counter()
    cursor = 0
    def predict(p):
        nonlocal cursor
        need(cursor<len(queue))
        raw,rec,digest = queue[cursor]
        cursor += 1
        need(sha256(p.encode()).hexdigest()==digest and count(p)==rec["input"])
        used.update(capture.meter(rec))
        return raw,rec["input"],rec["output"]
    observed = review.capture_case(query,record,count,predict,used,
                                    lambda _:None,lambda _:None,reverse=reverse)
    need(cursor==len(queue) and untimed(observed)==untimed(row))
    return capture.meter(used)


def events(row):
    return [
        dict(stage="plan",value=dict(case_id=row["case_id"],plan=row["plan"],
             receipt=row["planner"],planner_raw=row["planner_raw"])),
        dict(stage="packet",value=dict(case_id=row["case_id"],ranked=row["ranked"],
             decision=row["decision"]))]


def collect(prepared,weights,output,shard):
    cohort = shards.official_cohort()
    keys = shards.partition(cohort,shard)
    queries,corpus = qa.dev_inputs(prepared)
    need(set(queries)==set(corpus)==cohort)
    output = matched.reserve_output(output,pins=dict(PINS,shard=shard))
    journal = output.with_name(output.name+".journal")
    count,predict,physical = qa.load_model(weights/qa.MODEL,max_calls=LIMIT)
    rows = []
    with os.fdopen(os.open(journal,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"wb") as file:
        def checkpoint(stage,value):
            file.write(support.canonical(dict(stage=stage,value=value)).encode()+b"\n")
            file.flush()
            os.fsync(file.fileno())
        for i,k in enumerate(keys):
            need(physical["calls"]+4<=LIMIT)
            row = review.capture_case(queries[k],corpus[k],count,predict,physical,
                   lambda v:checkpoint("plan",v),lambda v:checkpoint("packet",v),
                   reverse=bool((i+shard)%2))
            rows.append(row)
            print("PROTECTED_QA_FROZEN_CASE",shard,i+1,capture.meter(physical),
                  row["decision"]["review_status"],flush=True)
    total = Counter()
    for r in rows:
        total.update(r["physical"])
    need(capture.meter(total)==capture.meter(physical) and total["calls"]<=LIMIT)
    seal = dict(PINS,shard=shard,cohort_sha=shards.cohort_digest(cohort),rows=rows,
                usage=capture.meter(physical),journal_sha=qa.sha(journal))
    digest = private.write_private(output,seal)
    print("PROTECTED_QA_PREDICTIONS",shard,digest,seal["usage"],flush=True)


def verify(prepared,weights,output,digest,shard):
    cohort = shards.official_cohort()
    keys = shards.partition(cohort,shard)
    queries,corpus = qa.dev_inputs(prepared)
    need(set(queries)==set(corpus)==cohort and qa.sha(output)==digest)
    seal = json.loads(output.read_bytes())
    journal = output.with_name(output.name+".journal")
    need(all(seal.get(k)==v for k,v in PINS.items()) and seal["shard"]==shard
         and seal["cohort_sha"]==shards.cohort_digest(cohort)
         and [r["case_id"] for r in seal["rows"]]==list(keys)
         and qa.sha(journal)==seal["journal_sha"])
    observed = [json.loads(line) for line in journal.read_bytes().splitlines()]
    need(observed==[e for r in seal["rows"] for e in events(r)])
    count,_,physical = qa.load_model(weights/qa.MODEL,max_calls=0)
    total = Counter()
    for i,r in enumerate(seal["rows"]):
        k = r["case_id"]
        total.update(replay_case(queries[k],corpus[k],r,count,reverse=bool((i+shard)%2)))
    need(not any(capture.meter(physical).values()) and capture.meter(total)==seal["usage"]
         and total["calls"]<=LIMIT)
    print("PROTECTED_QA_REPLAY_VERIFIED",shard,digest,seal["usage"],flush=True)
    return seal,queries,corpus


def judge_batch(seal,queries,corpus,data,digest):
    """Reuse the pinned independent scoring protocol without changing it."""
    normalized = []
    for r in seal["rows"]:
        arms = {}
        for name,old in PINS["judge_arm_mapping"].items():
            arms[name] = dict(r["arms"][old],ranked=r["ranked"])
        normalized.append(dict(case_id=r["case_id"],planner=r["planner"],
            physical=r["physical"],packing_ms=r["packing_ms"],arms=arms))
    out = export.build(dict(seal,rows=normalized),queries,corpus,data,digest)
    for diag,row in zip(out["rows"],seal["rows"],strict=True):
        d = row["decision"]
        diag.update(experiment="R12-R3",arm_mapping=PINS["judge_arm_mapping"],
                    relation_status=d["review_status"],
                    relation_usage=capture.meter(d["receipt"]),
                    classified_sources=d["classified_sources"],
                    unreviewed_sources=d["unreviewed_sources"],
                    review_ms=d["receipt"]["ms"],decision_ms=row["decision_ms"],
                    packet_changed=d["packet"]!=d["control"])
        for name,a in diag["arms"].items():
            logical = Counter(capture.meter(a["reader_usage"] or {}))
            if name=="guided":
                logical.update(capture.meter(row["planner"]))
                logical.update(capture.meter(d["receipt"]))
            a["logical_reader_usage"] = capture.meter(logical)
    batch.validate(out)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode",required=True)
    for mode in ("collect","export"):
        p = sub.add_parser(mode)
        for name in ("prepared","weights","prediction"):
            p.add_argument(name,type=Path)
        p.add_argument("--shard",type=int,required=True)
        if mode=="export":
            p.add_argument("data",type=Path)
            p.add_argument("output",type=Path)
            p.add_argument("--digest",required=True)
    a = parser.parse_args()
    if a.mode=="collect":
        collect(a.prepared,a.weights,a.prediction,a.shard)
    else:
        seal,q,c = verify(a.prepared,a.weights,a.prediction,a.digest,a.shard)
        # Labels are opened only after the independent replay is complete.
        data = original._sealed(a.data,original.DATASET_SHA256)
        value = judge_batch(seal,q,c,data,a.digest)
        print("PROTECTED_QA_BATCH",a.shard,private.write_private(a.output,value),
              len(value["requests"]),flush=True)


if __name__=="__main__":
    main()
