"""Build the private judge batch only after independent exact Reader replay."""
import argparse
from pathlib import Path

from . import v8_active_score as original
from . import v8_matched_qa as matched
from . import v8_reader_diagnostic as reader
from . import v8_reader_oracle_qa as private
from . import v8_source_support_capture as capture
from . import v8_source_support_replay as replay
from . import v8_source_support_probe as support
from . import v8_source_support_batch as batch
from . import v8_shared_shard as shards


def build(seal,queries,corpus,data,digest):
    cohort = shards.official_cohort()
    keys = shards.partition(cohort,seal["shard"])
    need = matched.require
    need([r["case_id"] for r in seal["rows"]] == list(keys))
    truth, required = {}, {}
    for g in data:
        k = "case-" + original.stable(g["question_id"])[:24]
        if k not in cohort:
            continue
        need(k not in truth)
        truth[k] = g
        refusal = "_abs" in g["question_id"]
        ids,lost = (set(),0) if refusal else original.labelled_turn_ids(g)
        need(not lost and (refusal or bool(ids)))
        required[k] = ids
    need(set(truth) == cohort and sum("_abs" in g["question_id"] for g in truth.values()) == 6
         and sum(map(len,required.values())) == 79)
    requests,rows = {},[]
    for row in seal["rows"]:
        k = row["case_id"]
        q,g,ids = queries[k],truth[k],required[k]
        refusal = "_abs" in g["question_id"]
        need(q["question"] == g["question"] and q["question_date"] == original.timestamp(g["question_date"]))
        visible = original._visible(g)
        diag = dict(case_id=k,category=g["question_type"],abstain=refusal,required=len(ids),
                    planner_status=row["planner"]["status"],planner_usage=capture.meter(row["planner"]),
                    physical_reader=row["physical"],packing_ms=row["packing_ms"],arms={})
        def add(axis,payload):
            key = batch.request_id(k,axis,payload)
            obj = dict(case_id=k,axis=axis,payload=payload)
            if key in requests:
                need(requests[key] == obj)
            else:
                requests[key] = obj
            return key
        for name in capture.ARMS:
            a = row["arms"][name]
            need(set(a["ranked"]) <= visible and set(a["packet"]) <= visible)
            p = reader.proposal(a["sealed"]["raw"],a["packet"]) if a["sealed"] else dict(status="absent",cited=[])
            refs = dict(full=None,cited=None,correctness=None)
            queued = []
            def enqueue(payload,axis):
                need(axis == support.AXIS)
                queued.append(add(axis,payload))
                return None,"queued"
            if a["sealed"]:
                replay.review(q,corpus[k],a["sealed"],a["seal_sha"],enqueue)
            if p["status"] == "hypothesis":
                need(len(queued) in (1,2))
                refs.update(full=queued[0],cited=queued[-1])
            else:
                need(not queued)
            if p["status"] in ("hypothesis","abstain"):
                value = p["private_answer"] if p["status"] == "hypothesis" else "ABSTAIN"
                refs["correctness"] = add("official",(g["question_type"],q["question"],g["answer"],value,refusal,None))
            diag["arms"][name] = dict(proposal_status=p["status"],ranked_hits=len(ids.intersection(a["ranked"])),
                packed_hits=len(ids.intersection(a["packet"])),cited_hits=len(ids.intersection(p["cited"])),
                reader_usage=a["receipt"],prompt_sha256=a["sealed"]["prompt_sha256"] if a["sealed"] else None,
                response_sha256=a["sealed"]["response_sha256"] if a["sealed"] else None,requests=refs)
        rows.append(diag)
    out = dict(schema="v8-support-judge-batch/1",shard=seal["shard"],cohort_sha=seal["cohort_sha"],
               prediction_sha=digest,reader_usage=seal["usage"],rows=rows,requests=requests)
    batch.validate(out)
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("prepared","weights","prediction","data","output"):
        p.add_argument(name,type=Path)
    p.add_argument("--digest",required=True)
    p.add_argument("--shard",type=int,required=True)
    a = p.parse_args()
    seal,q,c = capture.verify(a.prepared,a.weights,a.prediction,a.digest,a.shard)
    data = original._sealed(a.data,original.DATASET_SHA256)
    value = build(seal,q,c,data,a.digest)
    print("SUPPORT_QA_BATCH",a.shard,private.write_private(a.output,value),len(value["requests"]),flush=True)


if __name__ == "__main__":
    main()
