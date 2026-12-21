"""Development-only: exact source-bound short witnesses, never asserted atomic facts.

Use the original Qwen system and unchanged guarded candidate pool. Preserve all
baseline intervals; add at most two short source prefixes. No labels during
selection or dispatch. Only changed plans receive paired real-model calls.
"""
import asyncio
from collections import Counter
import json
from pathlib import Path
import re
import sys
import tempfile

from agent_memory.retrieval.evidence import SourceEvidence, SourceSpan
from agent_memory.retrieval.joint_packing import requires_context
from agent_memory.retrieval.premise_discovery import _BOUNDARY
from agent_memory.retrieval.minimum_evidence import minimum_evidence
from agent_memory.retrieval.analyzer import lexical_terms, query_content_anchors
from agent_memory.retrieval.coverage_plan import _term_key
from . import v8_qwen_native_budget as native
from . import v8_qwen_compact_budget as control

multi, src, plan = native.multi, native.src, native.plan
CAP = multi.CAP
MAX_ADDITIONS = 2
SYSTEM_SHA = "25b058cf8f150166ef557a2c5cc58157ae46018fc9e692e34e5ee230e8fcc0c0"
# Conservative rejection hints, not a claim that unmarked text is self-contained.
RISK = re.compile(r"\b(?:if|whether|unless|except|although|though|despite|only|not|never|no|"
                  r"actually|rather|instead|later|earlier|originally|previously|"
                  r"change[ds]?|correction|update[ds]?|revise[ds]?|"
                  r"maybe|might|could|probably|approximately|about|around|"
                  r"at least|at most|more than|less than|as of)\b|[’']t\b", re.I)
REFERENCE = re.compile(r"^(?:it|they|he|she|this|that|these|those|there|yes|no|sure|"
                       r"absolutely|thanks|great|okay|well|of course|as mentioned)\b", re.I)
DATE = re.compile(r"\d|\b(?:january|february|march|april|may|june|july|august|"
                  r"september|october|november|december|monday|tuesday|wednesday|"
                  r"thursday|friday|saturday|sunday|today|yesterday|tomorrow)\b", re.I)

def terms(text):
    return {_term_key(t) for t in lexical_terms(text)}

def prefix(item, anchors):
    text = item.text
    role = re.match(r"^(user|assistant): ", text)
    if not role or requires_context(text) or RISK.search(text):
        return None
    content = text[role.end():]
    if REFERENCE.match(content) or "\n" in content[:1]:
        return None
    boundary = _BOUNDARY.search(content)
    if not boundary:
        return None
    end = role.end() + boundary.end()
    head, tail = text[:end], text[end:]
    if not tail.strip() or DATE.search(tail) or "?" in head or "？" in head:
        return None
    # Abbreviations, initialisms, list headings and short fragments are not atoms.
    if not re.search(r"[A-Za-z]{3,}[.!。！]$", head) or len(lexical_terms(content[:boundary.end()])) < 6:
        return None
    if not anchors.intersection(terms(head)):
        return None
    ref = SourceEvidence.from_quote(item.id, text)
    return SourceEvidence(ref.source_id, ref.revision, ref.source_chars, SourceSpan(0, end))

def covers(refs, old):
    return all(any(r.source_id == x.source_id and r.revision == x.revision
                   and r.source_chars == x.source_chars
                   and r.span.start <= x.span.start and r.span.end >= x.span.end
                   for r in refs) for x in old)

def propose(bundle, question, baseline, diagnostics, count):
    if (diagnostics["branch"] in ("dependent_all", "incomplete_source", "empty_pool")
            or (not baseline.citations and (diagnostics["branch"] != "ordinary_fill"
                                          or diagnostics["update_ids"]))
            or any(m.metadata.get("excerpt") for m in bundle.relevant_memories)):
        return baseline
    anchors = {_term_key(t) for t in query_content_anchors(question)}
    if not anchors:
        return baseline
    selected = tuple(baseline.citations)
    current = baseline
    by_id = {m.id: m.text for m in bundle.relevant_memories}
    for _ in range(MAX_ADDITIONS):
        used = {r.source_id for r in selected}
        rendered = [by_id[r.source_id][r.span.start:r.span.end] for r in selected]
        known = set().union(*(terms(s) for s in rendered))
        candidates = []
        for rank, item in enumerate(bundle.relevant_memories):
            if item.id in used or len(selected) >= src.DEPTH:
                continue
            ref = prefix(item, anchors)
            if ref is None:
                continue
            body = item.text[:ref.span.end]
            words = terms(body)
            new_anchors = anchors.intersection(words) - known
            # Additional support must be a distinct source and bring new words.
            # Lexical gain is a proposal signal, not semantic sufficiency.
            if not words - known or body in rendered:
                continue
            refs = selected + (ref,)
            packet = minimum_evidence(bundle, question, ((refs,),), count_input=count,
                                      input_budget=CAP, item_limit=src.DEPTH)
            if packet.status != "covered":
                continue
            if not covers(packet.citations, refs):
                raise ValueError("witness lost existing or new span")
            candidates.append(((len(new_anchors), -rank, -packet.input_tokens), packet))
        if not candidates:
            break
        _, current = max(candidates, key=lambda x:x[0])
        selected = current.citations
    return current

def proposal_record(packet, rec=None):
    spans = src.coordinates(packet.citations)
    return dict(spans=spans, tokens=packet.input_tokens or 0, reader=rec)

async def compare_plans(memory, question, plans, bundle, diagnostics, count, planner, read):
    before = plans["joint_rescue"]
    after = propose(bundle, question, before, diagnostics, count)
    if after.citations == before.citations:
        if after.input_tokens != before.input_tokens:
            raise ValueError("unchanged plan count drift")
        return dict(changed=False, before=proposal_record(before), after=proposal_record(before))
    if not covers(after.citations, before.citations):
        raise ValueError("baseline evidence was dropped")
    verified = await memory.prepare_evidence(question, ((after.citations,),), reader=planner,
                                             input_budget=CAP, item_limit=src.DEPTH)
    if (verified.prompt != after.prompt or verified.citations != after.citations
            or verified.input_tokens != after.input_tokens):
        raise ValueError("guarded proposal differs from exact planning")
    async def dispatch(p):
        if not p.citations:
            return dict(calls=0,status="no_plan")
        result = await read(memory, question, p.citations, p.prompt)
        if result["calls"] != 1 or result["input"] != p.input_tokens:
            raise ValueError("dispatch drift")
        return result
    return dict(changed=True, before=proposal_record(before, await dispatch(before)),
                after=proposal_record(after, await dispatch(after)))

async def freeze(root, digest):
    trace, blind = root/"envelope-trace.json",root/"blind.json"
    frozen = json.loads(trace.read_bytes())
    if (src.sha(trace)!=digest or frozen["blind_sha256"]!=src.sha(blind)
            or frozen["data_sha256"]!=src.DATASET_SHA256 or frozen["schema"]!=plan.SCHEMA
            or frozen["budget"]!=CAP or frozen["model_calls"]!=0
            or len(frozen["rows"])!=50 or {x["case_id"] for x in frozen["rows"]}!=plan.development_ids()
            or control.digest(multi.SYSTEM)!=SYSTEM_SHA):
        raise ValueError("blind control drift")
    count,predict,usage=multi.load(root/"qwen35")
    runtime,planner=native.bind(count)
    read=multi.runner(count,predict)
    results={}
    with tempfile.TemporaryDirectory() as tmp:
        for i,(raw,f) in enumerate(zip(json.loads(blind.read_bytes())["rows"],frozen["rows"],strict=True)):
            q,c=raw["query"],raw["corpus"]
            if set(q)!={"question","case_id","question_date"} or q["case_id"]!=f["case_id"]:
                raise ValueError("query drift")
            c=plan.visible(q,c,{s["source_id"]:s["occurred_at"] for s in c["sessions"]})
            results[q["case_id"]]={}
            for ranker in plan.RANKERS:
                r=await native.replan(Path(tmp)/f"{i}-{ranker}.db",q,c,ranker,
                    f["rankers"][ranker],planner,count,read,on_plans=compare_plans)
                if "changed" not in r:
                    if r["envelope"]["status"]!="unsafe_input":
                        raise ValueError("unexpected early result")
                    r=dict(changed=False,before=dict(spans=[],tokens=0,reader=None),
                           after=dict(spans=[],tokens=0,reader=None))
                results[q["case_id"]][ranker]=r
            if runtime.receipts:
                raise ValueError("planner dispatched a model")
            print("WITNESS_PROGRESS",i+1,usage["calls"],flush=True)
    src.dev.write_new(root/"witness.json",dict(trace=digest,model=multi.REV,
                       system=SYSTEM_SHA,usage=dict(usage),rows=results))

def score(root,digest,data,log):
    path=root/"witness.json"
    trace=json.loads(path.read_bytes())
    source=json.loads((root/"envelope-score.json").read_bytes())
    expected=plan.development_ids()
    if (src.sha(path)!=digest or trace["trace"]!=source["trace_sha256"]
            or trace["model"]!=multi.REV or trace["system"]!=SYSTEM_SHA
            or src.sha(data)!=src.DATASET_SHA256 or set(trace["rows"])!=expected):
        raise ValueError("score identity drift")
    old, prior=control.parse(log.read_text())
    if old["trace_sha"]!=control.OLD_TRACE or old["usage"]!=control.OLD_USAGE:
        raise ValueError("historical control drift")
    for arm in control.ARMS:
        if tuple(old["totals"][arm][k] for k in control.FIELDS)!=control.OLD_TOTALS[arm]:
            raise ValueError("historical totals drift")
    truth={key:r for r in json.loads(data.read_bytes())
           if (key:="case-"+src.stable(r["question_id"])[:24]) in expected}
    totals={}; differences={}; cases=[]; usage=Counter()
    for ranker in plan.RANKERS:
        totals[ranker]=Counter()
        differences[ranker]={f:[] for f in ("exact","complete","false_return","full_cite")}
    for key in sorted(expected):
        raw=truth.pop(key)
        gold={} if "_abs" in raw["question_id"] else src.labels(raw)
        ref=src.literal_digest(raw["answer"]) if gold else None
        row=dict(case_id=key,answerable=int(bool(gold)),comparable=int(bool(ref)),rankers={})
        for ranker in plan.RANKERS:
            pair=trace["rows"][key][ranker]
            hist=prior[key]["arms"][ranker+"_joint"]
            metrics={}
            for arm in ("before","after"):
                p=pair[arm]
                cov=src.coverage(p["spans"],gold)
                rec=p["reader"]
                if not pair["changed"]:
                    if rec is not None:
                        raise ValueError("unchanged plan dispatched")
                    # Reuse only historical metrics, explicitly not a fresh QA run.
                    m=dict(hist)
                else:
                    if rec is None:
                        raise ValueError("missing paired read")
                    usage.update(calls=rec["calls"],input=rec.get("input",0),output=rec.get("output",0))
                    m=native.h.metrics(rec,gold,ref,cov["all_full"])
                    m["full_cite"]=src.coverage(rec.get("declared",[]),gold)["all_full"]
                    m["explicit_abstain"]=int(rec["status"]=="explicit_abstain")
                    m["invalid"]=int(rec["status"] not in ("accepted","explicit_abstain","no_plan"))
                    m["ms"]=rec.get("ms",0)
                if m["input"]!=p["tokens"]:
                    raise ValueError("budget/packet drift")
                m.update(complete=cov["all_full"],full_turns=cov["full_turns"],any_turns=cov["any_turns"])
                metrics[arm]=m
                totals[ranker].update({arm+"_"+f:m.get(f,0) for f in
                    ("calls","input","output","exact","complete","full_turns","any_turns",
                     "full_cite","false_return","returned","explicit_abstain","invalid")})
            if (metrics["before"]["complete"]!=hist["complete"]
                    or metrics["before"]["full_turns"]!=hist["full_turns"]
                    or metrics["before"]["input"]!=hist["input"]):
                raise ValueError("baseline plan metric drift")
            if pair["changed"]:
                totals[ranker]["changed"]+=1
                totals[ranker]["changed_answerable"]+=int(bool(gold))
                totals[ranker]["changed_comparable"]+=int(bool(ref))
                totals[ranker]["changed_exact_before"]+=metrics["before"]["exact"]
                totals[ranker]["changed_exact_after"]+=metrics["after"]["exact"]
                totals[ranker]["baseline_exact_drift"]+=int(metrics["before"]["exact"]!=hist["exact"])
            for field,gate in (("exact",bool(ref)),("complete",bool(gold)),
                               ("full_cite",bool(gold)),("false_return",not gold)):
                if gate:
                    differences[ranker][field].append(metrics["after"][field]-metrics["before"][field])
            row["rankers"][ranker]=dict(changed=pair["changed"],**metrics)
        cases.append(row)
    if truth or dict(usage)!=trace["usage"]:
        raise ValueError("usage or cohort drift")
    print("WITNESS",json.dumps(dict(trace=digest,qa_accuracy=None,
          scope="changed pairs rerun; unchanged historical metrics reused",
          usage=dict(usage),totals=totals,deltas={r:{f:control.delta(d) for f,d in ds.items()}
          for r,ds in differences.items()}),sort_keys=True),flush=True)
    for row in cases:
        print("WITNESS_CASE",json.dumps(row,separators=(",",":")),flush=True)

if __name__=="__main__":
    op,root,digest,*rest=sys.argv[1:]
    if op=="freeze":
        asyncio.run(freeze(Path(root),digest))
    elif op=="score":
        score(Path(root),digest,*(Path(p) for p in rest))
    else:
        raise ValueError("unknown command")
