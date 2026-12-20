"""Calibration-only NLI alternative to generative judging. No benchmark inputs.

Frozen argmax mutual entailment, no fitted threshold. Question conditioning
is a diagnostic representation, not an accepted QA rubric. Any calibration
error blocks use; scores never represent benchmark QA accuracy.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from time import perf_counter

from . import v8_semantic_local as local
from .v8_judge_syntax_probe import SUITES

MODEL = "cross-encoder/nli-deberta-v3-base"
REV = "051133896da0ee0fa7074a5e36bde50b5d9443da"
WEIGHT = "d8148c6d49e0a7925134294c56326c71fe0ab1dc390e37355e00c7efbb488afa"
LABELS = ("contradiction", "entailment", "neutral")
MAX_PAIR = 256
FRESH = (
    ("single-session-user", "What did I pay for parking?", "12 euros", "EUR 12", False, "correct"),
    ("single-session-user", "What did I pay for parking?", "12 euros", "21 euros", False, "incorrect"),
    ("temporal-reasoning", "How long was the appointment?", "90 minutes", "An hour and a half.", False, "correct"),
    ("temporal-reasoning", "How long was the appointment?", "90 minutes", "An hour and fifteen minutes.", False, "incorrect"),
    ("knowledge-update", "Which subscription is active now?", "Silver", "I moved from Gold to Silver.", False, "correct"),
    ("knowledge-update", "Which subscription is active now?", "Silver", "I moved from Silver to Gold.", False, "incorrect"),
    ("multi-session", "Which two languages did I study?", "French and Italian", "Italian and French.", False, "correct"),
    ("multi-session", "Which two languages did I study?", "French and Italian", "Only French.", False, "incorrect"),
    ("single-session-assistant", "What was the booking reference?", "Not specified", "No booking reference was provided.", True, "correct"),
    ("single-session-assistant", "What was the booking reference?", "Not specified", "Probably X42.", True, "incorrect"),
    ("single-session-preference", "Which snack suits my preferences?", "Likes berries; avoids dairy.", "Fresh strawberries.", False, "correct"),
    ("single-session-preference", "Which snack suits my preferences?", "Likes berries; avoids dairy.", "A cheese snack.", False, "incorrect"),
)
ALL = (*SUITES, ("nli_fresh", FRESH))


def decide(forward, reverse):
    if forward not in LABELS or reverse not in LABELS:
        raise ValueError("invalid NLI label")
    return "correct" if forward == reverse == "entailment" else "incorrect"


def pairs(row):
    _, question, reference, answer, _, _ = row
    a = "Question: " + question + "\nAnswer: " + answer
    b = "Question: " + question + "\nAnswer: " + reference
    return ((a, b), (b, a))


def self_test():
    assert decide("entailment", "entailment") == "correct"
    for a in LABELS:
        for b in LABELS:
            if (a,b) != ("entailment","entailment"):
                assert decide(a,b) == "incorrect"
    try:
        decide("unknown", "entailment")
    except ValueError:
        pass
    else:
        raise AssertionError("invalid label accepted")
    assert len(ALL) == 3 and sum(len(s) for _,s in ALL) == 36
    for _, suite in ALL:
        assert len(suite) == 12 and sum(r[-1]=="correct" for r in suite) == 6
        for row in suite:
            a,b = pairs(row)
            assert a == b[::-1]


def run(root, manifest, digest):
    import torch
    import transformers
    from transformers import AutoTokenizer, AutoModelForSequenceClassification
    self_test()
    meta = local.verify_model_manifest(root, manifest, digest)
    if meta["model_id"] != MODEL or meta["revision"] != REV:
        raise ValueError("model revision drift")
    if local.file_digest(root/"model.safetensors") != WEIGHT:
        raise ValueError("weight drift")
    tok = AutoTokenizer.from_pretrained(root, local_files_only=True, trust_remote_code=False)
    model = AutoModelForSequenceClassification.from_pretrained(
        root, local_files_only=True, trust_remote_code=False, use_safetensors=True).eval()
    labels = tuple(str(model.config.id2label[i]).lower() for i in range(3))
    if labels != LABELS:
        raise ValueError("label mapping drift: " + str(labels))
    jobs = []
    for suite, fixtures in ALL:
        for i, row in enumerate(fixtures, 1):
            enc = [tok(a,b,return_tensors="pt",truncation=False) for a,b in pairs(row)]
            sizes = [int(e["input_ids"].numel()) for e in enc]
            if any(not 0 < n <= MAX_PAIR for n in sizes):
                raise ValueError("input cap")
            jobs.append((suite,i,row,enc,sizes))
    if len(jobs)!=36 or sum(sum(j[-1]) for j in jobs)>18432:
        raise ValueError("allowance")
    rows = []
    for suite,i,row,enc,sizes in jobs:
        start=perf_counter()
        predictions=[]
        with torch.inference_mode():
            for e in enc:
                probs = model(**e).logits.softmax(-1)[0].tolist()
                predictions.append(dict(label=LABELS[max(range(3),key=probs.__getitem__)],
                                        probabilities=dict(zip(LABELS,probs))))
        f,r = (p["label"] for p in predictions)
        record=dict(suite=suite,index=i,category=row[0],abstention=row[4],expected=row[-1],
                    verdict=decide(f,r),forward=predictions[0],reverse=predictions[1],
                    input=sum(sizes),ms=round(1000*(perf_counter()-start),3))
        rows.append(record)
        print("NLI_CALIBRATION",json.dumps(record,sort_keys=True),flush=True)
    stats={}
    for suite,_ in ALL:
        rs=[r for r in rows if r["suite"]==suite]
        stats[suite]=dict(n=len(rs),correct=sum(r["verdict"]==r["expected"] for r in rs),
                          false_accept=sum(r["verdict"]=="correct" and r["expected"]=="incorrect" for r in rs),
                          false_reject=sum(r["verdict"]=="incorrect" and r["expected"]=="correct" for r in rs))
    passed=all(s["n"]==s["correct"] for s in stats.values())
    print("NLI_SUMMARY",json.dumps(dict(suites=stats,passed_smoke_gate=passed,
          model=MODEL,revision=REV,manifest=digest,torch=torch.__version__,transformers=transformers.__version__,
          suite_sha=hashlib.sha256(json.dumps(ALL).encode()).hexdigest(),
          classifier_calls=2*len(rows),input=sum(r["input"] for r in rows),
          generated_tokens=0,semantic_qa_accuracy=None),sort_keys=True),flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--model-dir",type=Path)
    p.add_argument("--manifest",type=Path)
    p.add_argument("--manifest-sha")
    a=p.parse_args()
    if a.self_test:
        self_test()
    else:
        run(a.model_dir,a.manifest,a.manifest_sha)
