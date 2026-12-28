"""Audit completed P3c diagnostic logs; never rerun models or grant delivery.

The public receipts lack judge request IDs and per-arm packing/planning latency.
Check the physical judge ledger bounds, not an invented exact reconstruction.
"""
import argparse
import ast
from collections import Counter
import json
import math
from pathlib import Path
import random
import re

from . import v8_shared_shard as shards

ARMS = ("control", "guided")
VIEWS = ("full", "cited", "correctness")
METERS = ("calls", "input", "output")
HASH = re.compile(r"[0-9a-f]{64}")
LINE = re.compile(r"(?:^|\s)SUPPORT_QA_(VERDICT|RESULT) (\{.*\})\s*$")
SEAL = re.compile(r"(?:^|\s)SUPPORT_QA_PREDICTIONS ([01]) ([0-9a-f]{64}) (\{.*\})\s*$")


def need(ok):
    if not ok:
        raise ValueError("invalid or incomplete P3c diagnostic")


def meters(value, calls, inp, out):
    need(all(type(value[k]) is int and value[k] >= 0 for k in METERS))
    n = value["calls"]
    need(n <= calls and n <= value["input"] <= inp*n and value["output"] <= out*n)
    return Counter({k: value[k] for k in METERS})


def elapsed(value):
    need(type(value) in (int, float) and math.isfinite(value) and value >= 0)
    return value


def verdict(arm, view):
    receipt = arm["views"][view]
    return "not_applicable" if receipt is None else receipt["verdict"]


def check_row(row):
    required = row["required"]
    need(type(required) is int and required >= 0 and row["abstain"] is (required == 0))
    need(set(row["arms"]) == set(ARMS))
    elapsed(row["packing_ms"])
    plan = meters(row["planner_usage"], 1, 512, 64)
    need(row["planner_status"] in ("valid", "invalid", "over_budget"))
    need(plan["calls"] == int(row["planner_status"] != "over_budget"))
    reader = plan.copy()
    judge_gross = Counter()
    seen = {}
    judge_floor = Counter()
    for name in ARMS:
        a = row["arms"][name]
        status = a["proposal_status"]
        need(status in ("absent", "invalid", "abstain", "hypothesis"))
        hits = [a[k+"_hits"] for k in ("cited", "packed", "ranked")]
        need(all(type(x) is int for x in hits) and 0 <= hits[0] <= hits[1] <= hits[2] <= required)
        need(status == "hypothesis" or hits[0] == 0)
        receipt = a["reader_usage"]
        p, y = a["prompt_sha256"], a["response_sha256"]
        if status == "absent":
            need(receipt is None and p is None and y is None and hits[1] == 0)
        else:
            need(isinstance(p, str) and HASH.fullmatch(p) and isinstance(y, str) and HASH.fullmatch(y))
            used = meters(receipt, 1, 512, 64)
            need(used["calls"] == 1)
            elapsed(receipt["ms"])
            signature = (receipt, y, status, hits[0])
            if p in seen:
                need(seen[p] == signature)
            else:
                seen[p] = signature
                reader.update(used)
        need(set(a["views"]) == set(VIEWS))
        gross = Counter()
        for v in VIEWS:
            j = a["views"][v]
            expected = status in ("hypothesis", "abstain") if v == "correctness" else status == "hypothesis"
            need((j is not None) == expected)
            if j is None:
                continue
            used = meters(j, 1, 768, 256)
            elapsed(j["ms"])
            need(j["verdict"] in ("yes", "no", "unresolved"))
            need((j["status"] == "blocked") == (used["calls"] == 0))
            need((j["verdict"] in ("yes", "no")) == (j["status"] == "valid"))
            gross.update(used)
            for k in METERS:
                judge_floor[k] = max(judge_floor[k], used[k])
        need(gross == meters(a["logical_judge_usage"] or dict.fromkeys(METERS, 0), 3, 768, 256))
        judge_gross.update(gross)
        strict = verdict(a, "correctness") if status == ("abstain" if row["abstain"] else "hypothesis") else "no"
        need(a["strict"] == strict)
        supported = not row["abstain"] and strict == "yes" and verdict(a,"full") == verdict(a,"cited") == "yes"
        conflict = verdict(a,"full") == "no" and verdict(a,"cited") == "yes"
        need(a["supported_correct"] is supported and a["support_conflict"] is conflict)
    need(row["arms"]["control"]["ranked_hits"] == row["arms"]["guided"]["ranked_hits"])
    need(reader == meters(row["physical_reader"], 3, 512, 64))
    return reader, judge_floor, judge_gross


def arm_summary(rows, name):
    pairs = [(r, r["arms"][name]) for r in rows]
    return dict(strict_yes=sum(a["strict"]=="yes" for r,a in pairs),
                unresolved=sum(a["strict"]=="unresolved" for r,a in pairs),
                supported_correct=sum(a["supported_correct"] for r,a in pairs),
                support_conflict=sum(a["support_conflict"] for r,a in pairs),
                full_supported=sum(verdict(a,"full")=="yes" for r,a in pairs),
                cited_supported=sum(verdict(a,"cited")=="yes" for r,a in pairs),
                wrong_refusal=sum(not r["abstain"] and a["proposal_status"]=="abstain" for r,a in pairs),
                wrong_answer_on_refusal=sum(r["abstain"] and a["proposal_status"]=="hypothesis" for r,a in pairs))


def paired(rows, field):
    def value(a):
        return a["strict"] if field == "strict" else "yes" if a["supported_correct"] else "unresolved" if (
            a["strict"] in ("yes","unresolved") and
            a["proposal_status"] == "hypothesis" and
            all(verdict(a,v) != "no" for v in ("full","cited")) and
            (a["strict"] == "unresolved" or any(verdict(a,v) == "unresolved" for v in ("full","cited")))
        ) else "no"
    pairs = [tuple(value(r["arms"][n]) for n in ARMS) for r in rows]
    n = len(pairs)
    need(n > 0)
    delta = [int(b=="yes")-int(a=="yes") for a,b in pairs]
    lower = sum(int(b=="yes")-int(a!="no") for a,b in pairs)
    upper = sum(int(b!="no")-int(a=="yes") for a,b in pairs)
    rng = random.Random(12)
    boot = sorted(sum(rng.choices(delta,k=n))/n for _ in range(10000))
    return dict(n=n, repaired=delta.count(1), regressed=delta.count(-1),
                delta=sum(delta)/n, unresolved_bounds=[lower/n,upper/n],
                exploratory_case_bootstrap_95=[boot[249],boot[9749]])


def audit_part(log, cohort, shard):
    rows, results, seals = [], [], []
    for line in log.splitlines():
        if match := LINE.search(line):
            kind, raw = match.groups()
            (rows if kind=="VERDICT" else results).append(json.loads(raw))
        if match := SEAL.search(line):
            s, digest, used = match.groups()
            seals.append((int(s),digest,ast.literal_eval(used)))
    need(len(results)==len(seals)==1)
    result, seal = results[0], seals[0]
    need(result["shard"] == seal[0] == shard and result["prediction_sha"] == seal[1]
         and result["cohort_sha"] == shards.cohort_digest(cohort)
         and result["n"] == len(rows) == 25
         and tuple(r["case_id"] for r in rows) == shards.partition(cohort,shard)
         and result["formal_gate"] is False and result["qa_accuracy"] is None
         and result["actual_cost"] is None)
    reader, floor, gross = Counter(), Counter(), Counter()
    for row in rows:
        a,b,c = check_row(row)
        reader.update(a);floor.update(b);gross.update(c)
    need(reader == meters(result["reader_usage"],75,512,64) == meters(seal[2],75,512,64))
    judge = meters(result["judge_usage"],150,768,256)
    need(all(floor[k] <= judge[k] <= gross[k] for k in METERS))
    need(type(result["distinct_judge_requests"]) is int and judge["calls"] <= result["distinct_judge_requests"] <= 150)
    need(result["arms"] == {n:arm_summary(rows,n) for n in ARMS})
    p = paired(rows,"strict")
    need(result["paired"] == {k:p[k] for k in ("repaired","regressed")})
    return rows, result


def audit(logs, cohort):
    parts = [audit_part(log,cohort,s) for s,log in enumerate(logs)]
    need(len(parts)==2)
    rows = [r for part,_ in parts for r in part]
    need(len({r["case_id"] for r in rows})==50 and sum(r["abstain"] for r in rows)==6
         and sum(r["required"] for r in rows)==79)
    answerable = [r for r in rows if not r["abstain"]]
    result = dict(formal_gate=False, qa_accuracy=None, actual_cost=None,
                  strict=paired(rows,"strict"), supported_correct=paired(answerable,"supported"),
                  arms={}, shard_receipts=[r for _,r in parts])
    for n in ARMS:
        stats = arm_summary(rows,n)
        stats["coverage"] = {k:dict(turns=sum(r["arms"][n][k+"_hits"] for r in answerable),
                            complete=sum(r["arms"][n][k+"_hits"]==r["required"] for r in answerable))
                             for k in ("ranked","packed","cited")}
        stats["views"] = {v:dict(Counter(verdict(r["arms"][n],v) for r in rows)) for v in VIEWS}
        totals = Counter()
        for r in rows:
            a = r["arms"][n]
            if a["reader_usage"]:
                totals.update({k:a["reader_usage"][k] for k in METERS})
            if n=="guided":
                totals.update(r["planner_usage"])
        stats["reader_logical_usage"] = dict(totals)
        stats["reader_only_ms"] = {str(q):sorted((r["arms"][n]["reader_usage"] or {"ms":0})["ms"] for r in rows)[math.ceil(q*len(rows))-1] for q in (.5,.95)}
        result["arms"][n] = stats
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("shard0",type=Path)
    p.add_argument("shard1",type=Path)
    a = p.parse_args()
    print(json.dumps(audit([a.shard0.read_text(),a.shard1.read_text()],shards.official_cohort()),sort_keys=True))
