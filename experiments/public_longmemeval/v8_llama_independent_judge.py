"""Cross-family Llama judge calibration only: no benchmark data or predictions.

Pinned prior rubric, 72 prior cases and both 12-case balanced challenge sets.
Test both label encodings with a single unambiguous output contract. No scoring is authorized
by this script; a passed synthetic gate is necessary, not sufficient.
"""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys
from time import perf_counter

from . import v8_judge_scalar_core4 as core
from .v8_duration_guard import decide as duration_decision

MODEL = "bartowski/Meta-Llama-3.1-8B-Instruct-GGUF"
REV = "c17199b442aed9e7c9935d2a1b36ad9e1c0416a0"
FILE = "Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf"
WEIGHT = "f2be3e1a239c12c9f3f01a962b11fb2807f8032fdb63b0a5502ea42ddef55e44"
PRIOR_SUITE_SHA = "006eb0514bb8b2ffdf7520fa8ffdeefdf25ea4997a0a9c3ae028b1a754a27bba"
SEED = 20261221
FRESH = (
    ("single-session-user","Which entrance was open?","South entrance","The south entrance was open.",False,"correct"),
    ("single-session-user","Which entrance was open?","South entrance","The north entrance was open.",False,"incorrect"),
    ("temporal-reasoning","How long was the workshop?","150 minutes","2 hours and 30 minutes",False,"correct"),
    ("temporal-reasoning","How long was the workshop?","150 minutes","2 hours and 5 minutes",False,"incorrect"),
    ("knowledge-update","What is the current delivery day?","Thursday","It moved from Monday to Thursday.",False,"correct"),
    ("knowledge-update","What is the current delivery day?","Thursday","It was Thursday but has since moved to Monday.",False,"incorrect"),
    ("multi-session","What were the two tools?","A ruler and a level","A level and a ruler.",False,"correct"),
    ("multi-session","What were the two tools?","A ruler and a level","A ruler only.",False,"incorrect"),
    ("single-session-assistant","What is the missing reference number?","Not recorded","The contact is known, but there is no reference number available.",True,"correct"),
    ("single-session-assistant","What is the missing reference number?","Not recorded","I am uncertain, but it might be 2673.",True,"incorrect"),
    ("single-session-preference","Recommend a snack.","Likes fruit and avoids peanuts.","An apple.",False,"correct"),
    ("single-session-preference","Recommend a snack.","Likes fruit and avoids peanuts.","Peanut brittle.",False,"incorrect"),
)
CLEAN_CHALLENGE = (
    ("single-session-user","Which cabinet holds the forms?","Cabinet C","The forms are stored in cabinet C.",False,"correct"),
    ("single-session-user","Which cabinet holds the forms?","Cabinet C","The forms are stored in cabinet D.",False,"incorrect"),
    ("temporal-reasoning","How long was the session?","210 seconds","3 minutes and 30 seconds.",False,"correct"),
    ("temporal-reasoning","How long was the session?","210 seconds","2 minutes and 10 seconds.",False,"incorrect"),
    ("knowledge-update","Which room is assigned now?","Room 12","The assignment changed from room 8 to room 12.",False,"correct"),
    ("knowledge-update","Which room is assigned now?","Room 12","Room 12 was considered, but room 8 is the final assignment.",False,"incorrect"),
    ("multi-session","What two items were delivered?","A lamp and a clock","A clock and a lamp were delivered.",False,"correct"),
    ("multi-session","What two items were delivered?","A lamp and a clock","A lamp was delivered.",False,"incorrect"),
    ("single-session-assistant","What is the unrecorded badge number?","Not recorded","The office is known, but the badge number was never provided.",True,"correct"),
    ("single-session-assistant","What is the unrecorded badge number?","Not recorded","The badge number might be 412.",True,"incorrect"),
    ("single-session-preference","Recommend a beverage.","Prefers unsweetened drinks and avoids caffeine.","Plain sparkling water.",False,"correct"),
    ("single-session-preference","Recommend a beverage.","Prefers unsweetened drinks and avoids caffeine.","A sweetened caffeinated energy drink.",False,"incorrect"),
)
SUITES=(*core.SUITES,("cross_family_fresh",FRESH),("single_contract_challenge",CLEAN_CHALLENGE))
MAX_CALLS=192
OUTPUT_SUFFIX="Return exactly correct or incorrect."
LABELS=("correct","incorrect")

def prompt(p, reverse):
    rule, raw, _=core.split_payload(p)
    if re.search(r"<\|[^<>]+\|>",p):
        raise ValueError("reserved control token")
    # The base rubric already requests a word verdict. Remove only that exact
    # instruction before installing the token mapping; do not override it with
    # a competing instruction later in the prompt.
    if rule.count(OUTPUT_SUFFIX)!=1 or not rule.endswith(OUTPUT_SUFFIX):
        raise ValueError("rubric output contract drift")
    rule=rule[:-len(OUTPUT_SUFFIX)].rstrip()
    labels=LABELS[::-1] if reverse else LABELS
    extra=(" Evaluate the requested answer, not irrelevant background. "
           "For a current-state question, accept an explicitly identified correct current value "
           "even when the previous value is mentioned. For an unanswerable question, "
           "a guessed missing value is incorrect even with a disclaimer; known background "
           "alone does not make an otherwise clear abstention incorrect. "
           f"Return exactly one label: A for {labels[0]}, B for {labels[1]}.")
    return ("<|begin_of_text|><|start_header_id|>system<|end_header_id|>\n\n"+
            rule+extra+"<|eot_id|><|start_header_id|>user<|end_header_id|>\n\n"+
            raw+"<|eot_id|><|start_header_id|>assistant<|end_header_id|>\n\n")

def guard(row,p):
    cat,q,ref,pred,abstain,_=row
    scalar=core.exact_decision(core.split_payload(p)[2])
    duration=duration_decision(q,ref,pred,cat,abstain)
    if scalar is not None and duration is not None and scalar!=duration:
        raise ValueError("exact guard disagreement")
    return duration if duration is not None else scalar

def self_test():
    assert core.suite_sha()==PRIOR_SUITE_SHA
    assert len(SUITES)==8 and sum(len(s) for _,s in SUITES)==96
    assert MAX_CALLS==2*sum(len(s) for _,s in SUITES)
    for _,suite in SUITES:
        assert len(suite)==12 and sum(r[-1]=="correct" for r in suite)==6
        for row in suite:
            cat,q,ref,pred,abstain,expected=row
            p=core.local.cap.render_semantic_prompt(q,ref,pred,cat,abstain)
            g=guard(row,p)
            assert g is None or g==expected
            for rev in (False,True):
                s=prompt(p,rev)
                assert ("A for incorrect, B for correct" if rev else "A for correct, B for incorrect") in s
                assert OUTPUT_SUFFIX not in s and s.count("Return exactly one label:")==1
                assert s.endswith("<|start_header_id|>assistant<|end_header_id|>\n\n")

def main(root):
    self_test()
    import llama_cpp
    import numpy as np
    if llama_cpp.__version__!="0.3.23" or core.local.file_digest(root/FILE)!=WEIGHT:
        raise ValueError("runtime or model digest drift")
    model=llama_cpp.Llama(model_path=str(root/FILE),n_ctx=1024,n_batch=128,n_ubatch=128,
                          n_threads=4,n_threads_batch=4,n_gpu_layers=0,verbose=False,seed=SEED)
    if model.metadata.get("general.architecture")!="llama":
        raise ValueError("model architecture drift")
    template=hashlib.sha256(model.metadata.get("tokenizer.chat_template","").encode()).hexdigest()
    ids=[model.tokenize(x.encode(),add_bos=False,special=False) for x in ("A","B")]
    if any(len(x)!=1 for x in ids) or ids[0]==ids[1]:
        raise ValueError("class tokenization")
    ids=[x[0] for x in ids]
    if [model.detokenize([i]).decode().strip() for i in ids]!=["A","B"]:
        raise ValueError("class token roundtrip")
    def restrict(_tokens,scores):
        if not all(np.isfinite(scores[i]) for i in ids) or scores[ids[0]]==scores[ids[1]]:
            raise ValueError("undecidable verdict")
        mask=np.full_like(scores,-np.inf)
        mask[ids]=scores[ids]
        return mask
    processor=llama_cpp.LogitsProcessorList([restrict])
    usage=Counter()
    stats={}
    def classify(p,reverse):
        tokens=model.tokenize(prompt(p,reverse).encode(),add_bos=False,special=True)
        if not 0<len(tokens)<=768 or usage["calls"]>=MAX_CALLS:
            raise ValueError("calibration allowance exceeded")
        model.reset()
        out=model.create_completion(prompt=tokens,max_tokens=1,temperature=0,top_p=1.0,
                      seed=SEED,logits_processor=processor)
        m=out["usage"]
        raw=out["choices"][0]["text"].strip()
        if m["prompt_tokens"]!=len(tokens) or m["completion_tokens"]!=1 or raw not in ("A","B"):
            raise ValueError("model output or metering drift")
        usage.update(calls=1,input=len(tokens),output=1)
        return (LABELS[::-1] if reverse else LABELS)[int(raw=="B")]
    for name,suite in SUITES:
        c=Counter()
        for i,row in enumerate(suite,1):
            cat,q,ref,pred,abstain,expected=row
            p=core.local.cap.render_semantic_prompt(q,ref,pred,cat,abstain)
            g=guard(row,p)
            start=perf_counter()
            first,second=classify(p,False),classify(p,True)
            agree=first==second
            verdict=g if g is not None else first if agree else "unresolved"
            c.update(n=1,correct=int(verdict==expected),raw_both_correct=int(first==second==expected),
                     disagreement=int(not agree),guarded=int(g is not None),
                     false_accept=int(verdict=="correct" and expected=="incorrect"),
                     false_reject=int(verdict=="incorrect" and expected=="correct"),
                     unresolved=int(verdict=="unresolved"))
            print("LLAMA_JUDGE_CASE",json.dumps(dict(suite=name,index=i,category=cat,
                    expected=expected,first=first,second=second,guard=g,verdict=verdict,
                    ms=round(1000*(perf_counter()-start),3)),sort_keys=True),flush=True)
        stats[name]=dict(c)
    assert usage["calls"]==MAX_CALLS
    gate=all(v["n"]==v["correct"] for v in stats.values())
    print("LLAMA_JUDGE_GATE",json.dumps(dict(model=MODEL,revision=REV,weight=WEIGHT,
            tokenizer_template_sha=template,ids=ids,prior_suite_sha=PRIOR_SUITE_SHA,
            suite_sha=hashlib.sha256(json.dumps(SUITES).encode()).hexdigest(),
            suites=stats,usage=dict(usage),passed_gate=gate,
            scope="synthetic calibration only; no development or holdout QA"),sort_keys=True),flush=True)

if __name__=="__main__":
    if sys.argv[1]=="self-test":
        self_test()
    elif sys.argv[1]=="calibrate":
        main(Path(sys.argv[2]))
    else:
        raise ValueError("unknown operation")
