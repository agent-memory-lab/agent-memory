"""Research-only: causal adjacent-turn retrieval keys versus raw BM25.

The key is never delivered as evidence; each selected occurrence resolves to
its unchanged original source. Both arms use the same guarded runtime,
selector, Qwen template, actual 256 input / 48 output cap, and case IDs.
No generated facts, labels, or holdout cases are used in retrieval.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import replace
import hashlib
import json
from math import ceil
from pathlib import Path
import sys
import tempfile
from time import perf_counter

from . import v8_qwen_native_budget as native
from . import v8_qwen_compact_budget as control
from .public_retrieval import BlindSession, bm25
from .v8_asof_probe import visible, stress

multi, src, plan = native.multi, native.src, native.plan
ARMS = ("raw", "context_key")
SCHEMA = "v8-causal-context-key/1"
PREVIOUS_WORDS = 96
RRF_K = 60
BLIND_SHA = "2b8e019ea6cfebf03a369bf649d8cd8fc28efc7eeb4475612128e5ec168ae572"


def context_keys(record):
    originals = src.turns(record)
    keys = []
    dependencies = {}
    for session in record["sessions"]:
        previous = None
        for i, turn in enumerate(session["turns"]):
            key = f"{session['source_id']}.t{i:04d}"
            row = originals[key]
            if previous is not None and previous[0] != turn["role"]:
                prior = originals[previous[1]]
                # Retrieval-only text, never promoted to a new claim.
                prefix = " ".join(prior.text.split()[:PREVIOUS_WORDS])
                keys.append(BlindSession(key, row.occurred_at, row.text + "\n" + prefix))
                dependencies[key] = (key, previous[1])
            else:
                keys.append(row)
                dependencies[key] = (key,)
            previous = (turn["role"], key)
    if {r.source_id for r in keys} != set(originals) or len(keys) != len(originals):
        raise ValueError("key identity drift")
    return originals, keys, dependencies


def ranked(question, record):
    originals, keys, dependencies = context_keys(record)
    raw = bm25(question, list(originals.values()), 2 * src.DEPTH)
    contextual = bm25(question, keys, 2 * src.DEPTH)
    scores = Counter()
    for ranking in (raw, contextual):
        for i, key in enumerate(ranking, 1):
            scores[key] += 1 / (RRF_K + i)
    fused = sorted(scores, key=lambda key: (-scores[key], key))
    arms = {"raw": [originals[k] for k in raw[:src.DEPTH]],
            "context_key": [originals[k] for k in fused[:src.DEPTH]]}
    if arms["raw"] != src.ranked(question, record, role_aware=False):
        raise ValueError("raw ranking drift")
    return arms, dependencies


async def replay(db, query, rows, planner, count, read):
    question = query["question"]
    scope = src.MemoryScope("development", session_id=query["case_id"])
    started = perf_counter()
    pipe = plan.EnvelopePool(await src.seed(db, scope, question, rows))
    pipe.arm = "envelope"
    seeded_ms = 1000 * (perf_counter() - started)
    started = perf_counter()
    async with src.AgentMemory.local(db, scope=scope, recall_pipeline=pipe,
                                    limits=src.CANDIDATE_LIMITS) as memory:
        q, bundle, _ = await memory._evidence_candidates(question)
        plan.require_validated_delivery(bundle)
        originals = {r.source_id:r.text for r in rows}
        if any(m.text != originals[m.id] for m in bundle.relevant_memories):
            raise ValueError("retrieval key reached delivered evidence")
        guarded = [m.id for m in bundle.relevant_memories]
        try:
            multi.wrap(multi.SYSTEM, question)
            for item in bundle.relevant_memories:
                multi.wrap(multi.SYSTEM, item.text)
        except ValueError:
            return dict(ranking=list(originals), guarded=guarded, spans=[], tokens=0,
                        calls=0,status="unsafe_input",seed_ms=seeded_ms,
                        e2e_ms=1000*(perf_counter()-started))
        snapshot = plan.snapshot_delivery_bundle(bundle)
        counter = planner.evidence_counter(q, multi.CAP)
        diagnostics = {}
        expected = plan.ranked_evidence(question, snapshot, count_input=counter,
                  input_budget=multi.CAP,item_limit=src.DEPTH,diagnostics=diagnostics)
        first = await memory.prepare_evidence(question, reader=planner,input_budget=multi.CAP)
        if expected != first:
            raise ValueError("native preparation mismatch")
        packet = first
        premises, updates = plan.joint_witness_plan(question,snapshot,diagnostics,
                    first,counter,budget=multi.CAP,preserve_baseline=True,rescue_only=True)
        if premises:
            candidate = await memory.prepare_evidence(question,premises,reader=planner,
                         input_budget=multi.CAP,item_limit=src.DEPTH)
            direct = plan.minimum_evidence(snapshot,question,premises,count_input=counter,
                         input_budget=multi.CAP,item_limit=src.DEPTH)
            if candidate != direct:
                raise ValueError("joint preparation mismatch")
            plan.require_primary_and_updates(candidate,premises,updates)
            if candidate.status == "covered":
                if not plan.preserves_spans(src.coordinates(first.citations),
                                            src.coordinates(candidate.citations)):
                    raise ValueError("joint rescue dropped baseline")
                packet = replace(candidate,status="partial")
        spans = src.coordinates(packet.citations)
        if set(k for k,_,_ in spans) - set(guarded):
            raise ValueError("unguarded packet")
        if not spans:
            if packet.prompt or packet.input_tokens:
                raise ValueError("unexpected empty packet")
            rec = dict(calls=0,status="no_plan")
        else:
            if packet.status != "partial" or not 0 < packet.input_tokens <= multi.CAP:
                raise ValueError("invalid native packet")
            if packet.input_tokens != count(multi.MultiReader.render(packet.prompt)):
                raise ValueError("actual reader count drift")
            rec = await read(memory,question,packet.citations,packet.prompt)
            if rec["calls"] != 1 or rec["input"] != packet.input_tokens:
                raise ValueError("dispatch drift")
        return dict(**rec,ranking=list(originals),guarded=guarded,spans=spans,
                    tokens=packet.input_tokens or 0,seed_ms=seeded_ms,
                    e2e_ms=1000*(perf_counter()-started))


async def freeze(root, digest):
    from .v8_mandatory_plan_audit import SCHEMA as BLIND_SCHEMA
    path = root/"blind.json"
    frozen = json.loads(path.read_bytes())
    if (src.sha(path) != digest or digest != BLIND_SHA
            or frozen["dataset"] != src.DATASET_SHA256 or frozen["schema"] != BLIND_SCHEMA
            or len(frozen["rows"]) != 50
            or {r["query"]["case_id"] for r in frozen["rows"]} != plan.development_ids()):
        raise ValueError("blind input drift")
    count,predict,usage = multi.load(root/"qwen35")
    runtime,planner = native.bind(count)
    read = multi.runner(count,predict)
    result = {}
    with tempfile.TemporaryDirectory() as tmp:
        for i, raw in enumerate(frozen["rows"]):
            q,c = raw["query"],raw["corpus"]
            if set(q) != {"question","case_id","question_date"}:
                raise ValueError("query metadata drift")
            receipts = {s["source_id"]:s["occurred_at"] for s in c["sessions"]}
            past = visible(q,c,receipts)
            injected, received = stress(q,c,receipts)
            if visible(q,injected,received) != past:
                raise ValueError("future or late source affected key pool")
            start = perf_counter()
            arms, deps = ranked(q["question"],past)
            rank_ms = 1000*(perf_counter()-start)
            valid = src.turns(past)
            if any(set(v) - valid.keys() for v in deps.values()):
                raise ValueError("invisible key dependency")
            result[q["case_id"]] = {"rank_ms":rank_ms,"arms":{}}
            # Alternate execution order to limit warm-cache ordering bias.
            order = ARMS if i % 2 == 0 else tuple(reversed(ARMS))
            for arm in order:
                row = await replay(Path(tmp)/f"{i}-{arm}.db",q,arms[arm],planner,count,read)
                row["key_dependencies"] = {k:list(deps[k]) for k in row["ranking"]} if arm == "context_key" else {}
                result[q["case_id"]]["arms"][arm] = row
            if runtime.receipts or usage["calls"] > 100:
                raise ValueError("unapproved planner or generation calls")
            print("KEY_PROGRESS",i+1,usage["calls"],flush=True)
    src.dev.write_new(root/"context-key.json",dict(schema=SCHEMA,blind_sha=digest,
                        model=multi.REV,usage=dict(usage),rows=result))


def percentile(values, p):
    return sorted(values)[ceil(p*len(values))-1] if values else None


def score(root,digest,data,log):
    path = root/"context-key.json"
    trace = json.loads(path.read_bytes())
    expected = plan.development_ids()
    if (src.sha(path) != digest or trace["schema"] != SCHEMA or trace["model"] != multi.REV
            or trace["blind_sha"] != BLIND_SHA or src.sha(data) != src.DATASET_SHA256
            or set(trace["rows"]) != expected):
        raise ValueError("score identity drift")
    old, prior = control.parse(log.read_text())
    if old["trace_sha"] != control.OLD_TRACE or old["usage"] != control.OLD_USAGE:
        raise ValueError("historical control drift")
    truth = {key:r for r in json.loads(data.read_bytes())
             if (key:="case-"+src.stable(r["question_id"])[:24]) in expected}
    totals = {a:Counter() for a in ARMS}
    times = {a:[] for a in ARMS}
    seed_times = {a:[] for a in ARMS}
    usage = Counter()
    diffs = {k:[] for k in ("candidate_complete","complete","exact","full_cite","false_return")}
    drift = Counter()
    cases=[]
    for key in sorted(expected):
        raw=truth.pop(key)
        gold={} if "_abs" in raw["question_id"] else src.labels(raw)
        ref=src.literal_digest(raw["answer"]) if gold else None
        row=dict(case_id=key,answerable=int(bool(gold)),comparable=int(bool(ref)),arms={})
        for arm in ARMS:
            rec=trace["rows"][key]["arms"][arm]
            cov=src.coverage(rec["spans"],gold)
            m=native.h.metrics(rec,gold,ref,cov["all_full"])
            del m["raw_exact"]
            m.update(candidate_turns=len(set(gold)&set(rec["guarded"])),
                     candidate_complete=int(bool(gold) and set(gold)<=set(rec["guarded"])),
                     full_turns=cov["full_turns"],
                     full_cite=src.coverage(rec.get("declared",[]),gold)["all_full"],
                     explicit_abstain=int(rec["status"]=="explicit_abstain"))
            if m["input"] != rec["tokens"] or m["input"]>multi.CAP or m["output"]>multi.OUT:
                raise ValueError("budget drift")
            if m["calls"]:
                usage.update(calls=m["calls"],input=m["input"],output=m["output"])
            totals[arm].update(m)
            times[arm].append(rec["e2e_ms"])
            seed_times[arm].append(rec["seed_ms"])
            row["arms"][arm]=m
        for field in ("complete","full_turns","input","exact","calls","full_cite","false_return"):
            drift[field]+=int(row["arms"]["raw"][field]!=prior[key]["arms"]["bm25_joint"][field])
        for field,gate in (("candidate_complete",bool(gold)),("complete",bool(gold)),
                           ("exact",bool(ref)),("full_cite",bool(gold)),("false_return",not gold)):
            if gate:
                diffs[field].append(row["arms"]["context_key"][field]-row["arms"]["raw"][field])
        cases.append(row)
    if (truth or dict(usage)!=trace["usage"] or sum(r["answerable"] for r in cases)!=44
            or sum(r["comparable"] for r in cases)!=39):
        raise ValueError("usage or cohort drift")
    # Retrieval-only key construction and both rankings are measured jointly.
    rank=[r["rank_ms"] for r in trace["rows"].values()]
    print("CONTEXT_KEY",json.dumps(dict(trace=digest,qa_accuracy=None,usage=dict(usage),
        totals=totals,raw_historical_case_drift=drift,
        deltas={k:control.delta(v) for k,v in diffs.items()},
        latency_ms={a:dict(recall_to_receipt_p50=percentile(times[a],.5),
                           recall_to_receipt_p95=percentile(times[a],.95),
                           seed_p95=percentile(seed_times[a],.95)) for a in ARMS},
        joint_ranking_p95_ms=percentile(rank,.95),
        scope="causal development retrieval comparison; literal scores only; no formal QA"),sort_keys=True))
    for row in cases:
        print("CONTEXT_KEY_CASE",json.dumps(row,separators=(",",":")))


if __name__=="__main__":
    op,root,digest,*rest=sys.argv[1:]
    if op=="freeze":
        asyncio.run(freeze(Path(root),digest))
    elif op=="score":
        score(Path(root),digest,*(Path(p) for p in rest))
    else:
        raise ValueError("unknown command")
