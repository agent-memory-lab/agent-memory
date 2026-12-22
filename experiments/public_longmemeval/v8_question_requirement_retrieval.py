"""Question-only requirement proposal: paired, development-only QA diagnostic.

Keep the historical candidate count, Reader and fragment selector. The only
new decision is which candidates the question-only retrieval plan requests.
No labels, source text or answer are passed to the proposal model. Reuse an
identical historical evidence packet rather than regenerate it. This is not a
trusted evidence verifier or a production policy.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
from time import perf_counter

from . import v8_shadow_fragment_fallback as old
from .public_retrieval import DATASET_SHA256, sha, stable
from .v8_bm25_oracle_qa_probe import load_sealed, save, reader_dependencies, read_one

SCHEMA = "v8-question-requirement-retrieval/1"
CONTROL = re.compile(r"<\|[^<>]+\|>|</?think>", re.I)
MAX_PROPOSALS = 30
MAX_READER = 30
MAX_QUERY_CHARS = 240


def proposal_prompt(question, date):
    value = json.dumps({"question": question, "reference_date": date},
                       ensure_ascii=False, separators=(",", ":"))
    if CONTROL.search(value):
        raise ValueError("reserved control token in prompt")
    return ("<|im_start|>system\n"
            "Plan memory retrieval, not the answer. Decompose the question into "
            "one or two standalone search queries for necessary facts. Preserve "
            "entities, time and conditions. Do not invent facts. Output only "
            "one query per line, no numbering or explanations. If a single "
            "query suffices, return the original question.<|im_end|>\n"
            "<|im_start|>user\n" + value + "<|im_end|>\n"
            "<|im_start|>assistant\n<think>\n\n</think>\n\n")


def parse_proposal(value, output):
    if type(output) is not int or not 0 < output < old.OUTPUT or CONTROL.search(value):
        return []
    lines = [s.strip() for s in value.strip().splitlines()]
    if not 1 <= len(lines) <= 2:
        return []
    if any(not s or len(s) > MAX_QUERY_CHARS or s.startswith(("-", "*", "{", "[", "#"))
           or re.match(r"\d+[.):]\s", s) for s in lines):
        return []
    if len({s.casefold() for s in lines}) != len(lines):
        return []
    return lines


def candidate_union(original, arms, eligible):
    """Keep the original candidate cardinality and at least its top half.

    Only already-visible, length-eligible IDs are permitted. One arm cannot
    consume the entire remaining pool. No answer or gold label is used.
    """
    if len(original) > 8 or len(set(original)) != len(original) or not set(original) <= eligible:
        raise ValueError("invalid original pool")
    if len(arms) > 2 or any(len(a) > 8 or len(set(a)) != len(a) or not set(a) <= eligible for a in arms):
        raise ValueError("invalid proposal pool")
    limit = len(original)
    if not limit or not arms:
        return list(original)
    result = list(original[:(limit+1)//2])
    for i in range(8):
        for arm in arms:
            if len(result) == limit:
                return result
            if i < len(arm) and arm[i] not in result:
                result.append(arm[i])
    return (result + [k for k in original if k not in result])[:limit]


def generate(prepared, model, plan_path):
    from .v8_candidate_depth import MAX_CHARS
    qa, diag, turns = reader_dependencies()
    plan = load_sealed(plan_path, old.PLAN_SHA)
    pins,cases = qa.inputs(prepared)
    if (plan["schema"] != diag.SCHEMA or plan["inputs"] != pins
            or plan["reader_revision"] != qa.READER_REV
            or plan["packer_sha"] != qa.PACKER_SHA or len(cases) != 50
            or len(plan["rows"]) != 50):
        raise ValueError("baseline identity drift")
    count,predict,combined = qa.load_reader(model)
    proposal_meter, reader_meter = Counter(), Counter()
    rows, arms = [], {}
    old_total = old_sent = 0
    for (q,rec),p in zip(cases,plan["rows"],strict=True):
        if p["case_id"] != q["case_id"] or p["ids"] != diag.ids_for(q,rec):
            raise ValueError("candidate drift")
        source = turns(rec)
        render = lambda s: old.packet(q,s,source)
        proposal_in = proposal_out = proposal_ms = 0
        proposal_calls = 0
        status = "historical_ready_not_rerun"
        ids = list(p["ids"])
        previous, current, previous_prompt, current_prompt = [], [], None, None
        scans = 0
        if p["spans"]:
            if count(qa.packet_text(q["question"],q["question_date"],p["spans"],source)) != p["input"]:
                raise ValueError("historical ready count drift")
        else:
            if p["input"] or p["status"] == "ready":
                raise ValueError("historical blocked drift")
            previous,previous_prompt,_ = old.select_spans(q["question"],ids,source,render,count)
            old_sent += bool(previous)
            old_total += count(previous_prompt) if previous_prompt is not None else 0
            status = "no_proposal"
            proposals = []
            if ids:
                try:
                    prompt = proposal_prompt(q["question"],q["question_date"])
                except ValueError as exc:
                    if str(exc) != "reserved control token in prompt":
                        raise
                    prompt = None
                if prompt is not None and 0 < count(prompt) <= old.INPUT:
                    if proposal_meter["calls"] >= MAX_PROPOSALS:
                        raise ValueError("proposal call limit")
                    started = perf_counter()
                    value,proposal_in,proposal_out = predict(prompt)
                    proposal_ms = round(1000*(perf_counter()-started),3)
                    if proposal_in != count(prompt) or not 0 <= proposal_out <= old.OUTPUT:
                        raise ValueError("proposal receipt drift")
                    proposal_meter.update(calls=1,input=proposal_in,output=proposal_out)
                    proposal_calls = 1
                    proposals = parse_proposal(value,proposal_out)
                    status = "valid" if proposals else "invalid_or_truncated"
            eligible = {k for k,s in source.items() if len(s.text) <= MAX_CHARS}
            if proposals:
                ranked = [[k for k,size in qa.ranked_turns(sub,rec)[:8] if size <= MAX_CHARS]
                          for sub in proposals]
                ids = candidate_union(p["ids"],ranked,eligible)
            if ids == p["ids"]:
                current,current_prompt = previous,previous_prompt
            else:
                current,current_prompt,scans = old.select_spans(q["question"],ids,source,render,count)
        # Compare actual rendered prompts AND original coordinates; do not
        # silently reuse a prediction when identical text has different sources.
        changed = current != previous or current_prompt != previous_prompt
        if changed and current_prompt is not None and reader_meter["calls"] >= MAX_READER:
            raise ValueError("Reader call limit")
        r = read_one(current_prompt if changed else None,current if changed else [],
                     count,predict,blocked=("new_no_fragment" if changed else
                     "historical_ready_not_rerun" if p["spans"] else "reuse_fragment"))
        reader_meter.update(calls=r["calls"],input=r["input"],output=r["output"])
        arms[q["case_id"]] = dict(original=list(p["ids"]),new=ids,
             old_spans=previous,new_spans=current,changed=changed,
             old_input=count(previous_prompt) if previous_prompt is not None else 0,
             new_input=count(current_prompt) if current_prompt is not None else 0)
        rows.append(dict(case_id=q["case_id"],prior_ready=bool(p["spans"]),
             spans=current if r["calls"] else [],scans=scans,
             proposal_status=status,proposal_calls=proposal_calls,
             proposal_input=proposal_in,proposal_output=proposal_out,
             proposal_ms=proposal_ms,packet_changed=changed,**r))
        print("REQUIREMENT_CASE",len(rows),flush=True)
    old.validate(rows,reader_meter)
    if old_sent != 29 or old_total != 6728:
        raise ValueError("historical fragment projection drift")
    for key in ("calls","input","output"):
        if combined.get(key,0) != proposal_meter[key]+reader_meter[key]:
            raise ValueError("combined model receipt drift")
    # Keep old scoring contract, explicitly tag the separate experimental arm.
    return dict(schema=old.SCHEMA,experiment=SCHEMA,formal_gate=False,
                plan_sha=old.PLAN_SHA,reader_revision=qa.READER_REV,
                usage=dict(reader_meter),proposal_usage=dict(proposal_meter),
                candidate_arms=arms,rows=rows)


def score(pred,digest,data,model,upstream):
    from .v8_candidate_depth import labelled_turn_ids
    if sha(data)!=DATASET_SHA256:
        raise ValueError("dataset drift")
    frozen=load_sealed(pred,digest)
    if frozen.get("experiment")!=SCHEMA:
        raise ValueError("experiment drift")
    old.validate(frozen["rows"],frozen["usage"])
    arms=frozen["candidate_arms"]
    ids={r["case_id"] for r in frozen["rows"]}
    if set(arms)!=ids:
        raise ValueError("candidate arm drift")
    result=old.score(pred,digest,data,model,upstream)
    gold={}
    for raw in json.loads(data.read_text()):
        key="case-"+stable(raw["question_id"])[:24]
        if key in ids:
            gold[key]=raw
    if set(gold)!=ids:
        raise ValueError("development cohort drift")
    for row in result["cases"]:
        key=row["case_id"]
        arm=arms[key]
        required,unusable=labelled_turn_ids(gold[key])
        assessable=bool(required) and not unusable and not row["abstain"] and not row["prior_ready"]
        if (len(arm["original"])!=len(arm["new"]) or len(set(arm["new"]))!=len(arm["new"])
                or len(arm["new"])>8 or bool(arm["changed"])!=row["packet_changed"]
                or not {s[0] for s in arm["new_spans"]}<=set(arm["new"])
                or not {s[0] for s in arm["old_spans"]}<=set(arm["original"])):
            raise ValueError("candidate contract drift")
        row.update(candidate_changed=arm["original"]!=arm["new"],
                   old_input=arm["old_input"],new_input=arm["new_input"])
        for name,keys in (("old_candidate",arm["original"]),("new_candidate",arm["new"]),
                          ("old_fragment",[s[0] for s in arm["old_spans"]]),
                          ("new_fragment",[s[0] for s in arm["new_spans"]])):
            row[name+"_hits"]=len(required&set(keys)) if assessable else None
            row[name+"_complete"]=required<=set(keys) if assessable else None
        if row["status"]=="reuse_fragment":
            row["verdict"]="reuse_historical_fragment"
    cohort=[r for r in result["cases"] if not r["prior_ready"]]
    result.update(schema=SCHEMA,scope="question-only proposal; changed packets scored, unchanged reuse historical",
                  verdicts=dict(Counter(r["verdict"] for r in cohort)),
                  proposal_usage=frozen["proposal_usage"],
                  candidate_changed=sum(r["candidate_changed"] for r in cohort),
                  packet_changed=sum(r["packet_changed"] for r in cohort))
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("generate","score"))
    for name in ("prepared","model","plan","pred","data","upstream","output"):
        p.add_argument("--"+name,type=Path)
    p.add_argument("--pred-sha")
    a=p.parse_args()
    out=(generate(a.prepared,a.model,a.plan) if a.command=="generate" else
         score(a.pred,a.pred_sha,a.data,a.model,a.upstream))
    save(a.output,out)
    print("REQUIREMENT_SEAL",a.command,sha(a.output),flush=True)


if __name__=="__main__":
    main()
