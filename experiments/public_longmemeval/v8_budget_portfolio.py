"""Development-only exact-budget portfolio: replace redundant whole turns, not guards.

All choices use the question and the same authorized candidate pool. No gold
or answer is read until both plans and actual Reader outputs have been frozen.
Only ordinary independent whole-turn plans are eligible; changes are measured
as paired real QA proposals, not semantic sufficiency.
"""
import asyncio
from collections import Counter
from fractions import Fraction
import json
from pathlib import Path
import sys
import tempfile

from agent_memory.retrieval.analyzer import lexical_terms
from agent_memory.retrieval.coverage_plan import _term_key, coverage_plan, explicit_endpoints
from agent_memory.retrieval.evidence import SourceEvidence
from agent_memory.retrieval.joint_packing import requires_context
from agent_memory.retrieval.minimum_evidence import minimum_evidence
from . import v8_source_witness as w

CAP = w.CAP
MAX_EVENTS = 8


def balance(groups, hits, weights):
    """Exact weighted coverage across clauses, no reward for duplicated terms."""
    ratios = [Fraction(sum(weights[t] for t in group & hits),
                       sum(weights[t] for t in group)) for group in groups]
    return (min(ratios), sum(ratios))


def propose(bundle, question, baseline, diagnostics, count):
    diagnostics["portfolio_trials"] = 0
    diagnostics["portfolio_feasible"] = 0
    rows = tuple(bundle.relevant_memories)
    if (diagnostics["branch"] != "ordinary_fill" or diagnostics["update_ids"]
            or not 0 < len(rows) <= MAX_EVENTS
            or any(m.metadata.get("excerpt") for m in rows)):
        return baseline
    # This first ablation does not replace contextual/qualified material.
    if any(requires_context(m.text) for m in rows):
        return baseline
    groups = tuple(g.anchors for g in coverage_plan(
        question, (), explicit_endpoints(question) or (question,)).groups)
    if not groups or any(not g for g in groups):
        return baseline
    anchors = set().union(*groups)
    refs = {m.id: SourceEvidence.from_quote(m.id, m.text) for m in rows}
    if len(refs) != len(rows) or any(refs.get(r.source_id) != r for r in baseline.citations):
        return baseline
    hits = {m.id: anchors.intersection(map(_term_key, lexical_terms(m.text))) for m in rows}
    freq = Counter(t for terms in hits.values() for t in terms)
    weights = {t: len(rows) + 1 - freq[t] for t in anchors}
    rank = {m.id: i for i,m in enumerate(rows)}
    # Keep baseline sources with no lexical anchors: possible nonlexical premises.
    required = {r.source_id for r in baseline.citations if not hits[r.source_id]}
    optional = [m.id for m in rows if hits[m.id]]

    def quality(keys):
        return balance(groups, set().union(*(hits[k] for k in keys)), weights)

    baseline_quality = quality([r.source_id for r in baseline.citations])
    best = None
    for mask in range(1, 1 << len(optional)):
        keys = required | {k for i,k in enumerate(optional) if mask & (1 << i)}
        value = quality(keys)
        if value <= baseline_quality:
            continue
        selected = tuple(refs[m.id] for m in rows if m.id in keys)
        diagnostics["portfolio_trials"] += 1
        packet = minimum_evidence(bundle, question, ((selected,),),
                        count_input=count, input_budget=CAP, item_limit=w.src.DEPTH)
        if packet.status != "covered":
            continue
        diagnostics["portfolio_feasible"] += 1
        if set(packet.citations) != set(selected):
            raise ValueError("whole-source portfolio changed spans")
        # Prefer specific relevance and less input on equal coverage.
        strength = sum(weights[t] * max(len(rows)-rank[k] for k in keys if t in hits[k])
                       for t in set().union(*(hits[k] for k in keys)))
        score = value, strength, -packet.input_tokens, -len(selected)
        if best is None or score > best[0]:
            best = score, packet
    return baseline if best is None else best[1]


async def compare(memory, question, plans, bundle, diagnostics, count, planner, read):
    before = plans["joint_rescue"]
    after = propose(bundle, question, before, diagnostics, count)
    meta = {k: diagnostics[k] for k in ("portfolio_trials","portfolio_feasible")}
    if after.citations == before.citations:
        if after.input_tokens != before.input_tokens:
            raise ValueError("unchanged count drift")
        return dict(changed=False, before=w.proposal_record(before),
                    after=w.proposal_record(before), **meta)
    verified = await memory.prepare_evidence(question, ((after.citations,),), reader=planner,
                                             input_budget=CAP, item_limit=w.src.DEPTH)
    if verified != after or not 0 < after.input_tokens <= CAP:
        raise ValueError("guarded proposal differs from exact planning")

    async def dispatch(p):
        if not p.citations:
            return dict(calls=0, status="no_plan")
        result = await read(memory, question, p.citations, p.prompt)
        if result["calls"] != 1 or result["input"] != p.input_tokens:
            raise ValueError("dispatch drift")
        return result

    return dict(changed=True, before=w.proposal_record(before, await dispatch(before)),
                after=w.proposal_record(after, await dispatch(after)), **meta)


async def freeze(root, digest):
    trace, blind = root/"envelope-trace.json",root/"blind.json"
    frozen = json.loads(trace.read_bytes())
    src, plan = w.src, w.plan
    if (src.sha(trace)!=digest or frozen["blind_sha256"]!=src.sha(blind)
            or frozen["data_sha256"]!=src.DATASET_SHA256 or frozen["schema"]!=plan.SCHEMA
            or frozen["budget"]!=CAP or frozen["model_calls"]!=0
            or len(frozen["rows"])!=50
            or {x["case_id"] for x in frozen["rows"]}!=plan.development_ids()
            or w.control.digest(w.multi.SYSTEM)!=w.SYSTEM_SHA):
        raise ValueError("blind control drift")
    count,predict,usage=w.multi.load(root/"qwen35")
    runtime,planner=w.native.bind(count)
    read=w.multi.runner(count,predict)
    results={}
    stats=Counter()
    with tempfile.TemporaryDirectory() as tmp:
        for i,(raw,f) in enumerate(zip(json.loads(blind.read_bytes())["rows"],frozen["rows"],strict=True)):
            q,c=raw["query"],raw["corpus"]
            if set(q)!={"question","case_id","question_date"} or q["case_id"]!=f["case_id"]:
                raise ValueError("query drift")
            c=plan.visible(q,c,{s["source_id"]:s["occurred_at"] for s in c["sessions"]})
            results[q["case_id"]]={}
            for ranker in plan.RANKERS:
                r=await w.native.replan(Path(tmp)/f"{i}-{ranker}.db",q,c,ranker,
                    f["rankers"][ranker],planner,count,read,on_plans=compare)
                if "changed" not in r:
                    if r["envelope"]["status"]!="unsafe_input":
                        raise ValueError("unexpected early result")
                    r=dict(changed=False,before=dict(spans=[],tokens=0,reader=None),
                           after=dict(spans=[],tokens=0,reader=None))
                results[q["case_id"]][ranker]=r
                for field in ("changed","portfolio_trials","portfolio_feasible"):
                    stats[ranker+"_"+field]+=int(r.get(field,0))
            if runtime.receipts:
                raise ValueError("planner dispatched a model")
            print("PORTFOLIO_PROGRESS",i+1,usage["calls"],flush=True)
    src.dev.write_new(root/"witness.json",dict(trace=digest,model=w.multi.REV,
                       system=w.SYSTEM_SHA,usage=dict(usage),rows=results))
    print("PORTFOLIO_BLIND",json.dumps(dict(stats),sort_keys=True),flush=True)


if __name__=="__main__":
    op,root,digest,*rest=sys.argv[1:]
    if op=="freeze":
        asyncio.run(freeze(Path(root),digest))
    elif op=="score":
        w.score(Path(root),digest,*(Path(p) for p in rest))
    else:
        raise ValueError("unknown command")
