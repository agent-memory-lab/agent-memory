"""Blind whole-turn packing preflight and independent post-freeze fit audit.

No Reader generation, judge, answer or label input in collect. The evaluator
only reads labelled coordinates for the fixed 50-case development cohort.
A rendered required-set witness proves fit; exceeding the canonical order
does NOT prove infeasibility for every order or compressed representation.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
from time import perf_counter
from hashlib import sha256

from . import v8_active_qa as qa
from . import v8_active_score as original
from . import v8_joint_packing as joint
from . import v8_matched_qa as matched
from . import v8_reader_oracle_preflight as oracle
from . import v8_reader_oracle_qa as private
from . import v8_shared_shard as shards

BUDGETS = (256, 512)
FIT_BUDGETS = (256, 512, 1024, 2048)
PINS = dict(matched.PINS, schema="v8-joint-packing-preflight/1",
            budgets=list(BUDGETS), fit_budgets=list(FIT_BUDGETS),
            reader_calls=0, formal_gate=False, delivery_authorized=False)
need = matched.require


def packet_digest(query, pool, packet):
    return sha256(qa.prompt(qa.ANSWER, query, [pool[k] for k in packet]).encode()).hexdigest()


def case_selection(query, record, count):
    results = {}
    ranked, pool = None, None
    for budget in BUDGETS:
        started = perf_counter()
        p, r, selected = joint.orders(query, record, count, budget)
        elapsed = (perf_counter()-started)*1000
        if ranked is not None:
            need(ranked == r and pool == p)
        ranked, pool = r,p
        results[str(budget)] = dict(selected, control=list(selected["control"]),
            joint=list(selected["joint"]), elapsed_ms=elapsed,
            control_sha=packet_digest(query,pool,selected["control"]),
            joint_sha=packet_digest(query,pool,selected["joint"]))
    return dict(case_id=query["case_id"], ranked=list(ranked), budgets=results)


def validate_selection(row, query, record, count):
    expected = case_selection(query,record,count)
    need(row["case_id"] == expected["case_id"] and row["ranked"] == expected["ranked"]
         and set(row["budgets"]) == set(expected["budgets"]))
    for b in expected["budgets"]:
        a, e = row["budgets"][b], expected["budgets"][b]
        need(matched.number(a["elapsed_ms"])
             and {k:v for k,v in a.items() if k != "elapsed_ms"}
             == {k:v for k,v in e.items() if k != "elapsed_ms"})
    return row


def required_fit(query, pool, ranked, required, count):
    if required is None:
        return dict(status="refusal", required_tokens=None, fit=[])
    if not required <= pool.keys():
        return dict(status="not_visible", required_tokens=None, fit=[])
    if not required <= set(ranked):
        return dict(status="not_in_pool", required_tokens=None, fit=[])
    if len(required) > 24 or any(len(pool[k].text)>4096 for k in required):
        return dict(status="whole_turn_contract_excluded", required_tokens=None, fit=[])
    packet = [pool[k] for k in ranked if k in required]
    n = joint._checked_count(count,qa.prompt(qa.ANSWER,query,packet))
    return dict(status="canonical_measured", required_tokens=n,
                fit=[b for b in FIT_BUDGETS if n <= b])


def audit_case(row, query, record, required, count):
    pool = qa.projection(record,query["question_date"])
    fit = required_fit(query,pool,row["ranked"],required,count)
    ids = required or set()
    out = dict(case_id=row["case_id"], required=len(ids), refusal=required is None,
               candidate_hits=len(ids.intersection(row["ranked"])), **fit, budgets={})
    for b in BUDGETS:
        v = row["budgets"][str(b)]
        item = {k:v[k] for k in ("control_tokens","joint_tokens","trials","stop","elapsed_ms")}
        for arm in ("control","joint"):
            item[arm+"_hits"] = len(ids.intersection(v[arm]))
            item[arm+"_whole"] = bool(ids) and ids <= set(v[arm])
        item["same_packet"] = v["control"] == v["joint"]
        out["budgets"][str(b)] = item
    return out


def summarize(rows):
    need(len(rows)==50 and len({r["case_id"] for r in rows})==50
         and sum(r["refusal"] for r in rows)==6 and sum(r["required"] for r in rows)==79)
    answerable = [r for r in rows if not r["refusal"]]
    result = dict(PINS,n=50,answerable=44,labelled_turns=79,
        fit_status=dict(Counter(r["status"] for r in answerable)),
        canonical_fit={str(b):sum(b in r["fit"] for r in answerable) for b in FIT_BUDGETS},
        budgets={},qa_accuracy=None)
    for b in BUDGETS:
        values = [r["budgets"][str(b)] for r in answerable]
        result["budgets"][str(b)] = dict(
            control_hits=sum(v["control_hits"] for v in values),
            joint_hits=sum(v["joint_hits"] for v in values),
            control_whole=sum(v["control_whole"] for v in values),
            joint_whole=sum(v["joint_whole"] for v in values),
            repair=sum(v["joint_whole"] and not v["control_whole"] for v in values),
            regress=sum(v["control_whole"] and not v["joint_whole"] for v in values),
            canonical_fit_but_both_missing=sum(b in r["fit"] and
                not r["budgets"][str(b)]["control_whole"] and
                not r["budgets"][str(b)]["joint_whole"] for r in answerable))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode",required=True)
    for mode in ("collect","audit"):
        p = sub.add_parser(mode)
        for field in ("prepared","weights","selection"):
            p.add_argument(field,type=Path)
        if mode=="audit":
            p.add_argument("data",type=Path)
            p.add_argument("--digest",required=True)
    a = parser.parse_args()
    keys = shards.official_cohort()
    queries,corpus = qa.dev_inputs(a.prepared)
    need(set(queries)==set(corpus)==keys)
    count, _, physical = qa.load_model(a.weights / qa.MODEL,max_calls=0)
    if a.mode=="collect":
        rows = [case_selection(queries[k],corpus[k],count) for k in sorted(keys)]
        need(not any(physical.values()))
        seal = dict(PINS,cohort_sha=shards.cohort_digest(keys),rows=rows)
        print("JOINT_SELECTION_FROZEN",private.write_private(a.selection,seal),flush=True)
        return
    need(qa.sha(a.selection)==a.digest)
    seal = json.loads(a.selection.read_bytes())
    need(all(seal.get(k)==v for k,v in PINS.items()) and
         seal["cohort_sha"]==shards.cohort_digest(keys) and
         [r["case_id"] for r in seal["rows"]]==sorted(keys))
    for row in seal["rows"]:
        k=row["case_id"]
        validate_selection(row,queries[k],corpus[k],count)
    # First access to evaluator data: all blind selection and replay checks passed.
    data=original._sealed(a.data,original.DATASET_SHA256)
    labels=oracle.coordinates(data,keys)
    rows=[audit_case(r,queries[r["case_id"]],corpus[r["case_id"]],
                     labels[r["case_id"]],count) for r in seal["rows"]]
    need(not any(physical.values()))
    report=summarize(rows)
    for row in rows:
        print("JOINT_PACK_CASE",json.dumps(row,sort_keys=True,allow_nan=False),flush=True)
    print("JOINT_PACK_RESULT",json.dumps(report,sort_keys=True,allow_nan=False),flush=True)


if __name__=="__main__":
    main()
