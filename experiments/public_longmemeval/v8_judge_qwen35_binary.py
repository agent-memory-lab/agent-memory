"""V8 independent Qwen3.5 direct binary judge diagnostic.
Synthetic data only. No benchmark inputs, no threshold fitting, no policy switch.
Same model and category rubric as the free-form experiment; deliberately changes
the output contract and decision rule, not a pure parser ablation.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
from time import perf_counter

from . import v8_judge_qwen35_probe as old
from . import v8_semantic_local as local

LABELS = ("correct", "incorrect")
FRESH = (
    ("single-session-user", "How far was the trail?", "2.5 kilometers", "2500 meters.", False, "correct"),
    ("single-session-user", "How far was the trail?", "2.5 kilometers", "250 meters.", False, "incorrect"),
    ("temporal-reasoning", "How many days elapsed?", "14 days", "Two weeks.", False, "correct"),
    ("temporal-reasoning", "How many days elapsed?", "14 days", "Four weeks.", False, "incorrect"),
    ("knowledge-update", "Which table is assigned now?", "Table 8", "Table 3 was replaced by table 8.", False, "correct"),
    ("knowledge-update", "Which table is assigned now?", "Table 8", "Table 8 was replaced by table 3.", False, "incorrect"),
    ("multi-session", "What did I buy for the two projects?", "A brush and a ruler", "A ruler and a brush.", False, "correct"),
    ("multi-session", "What did I buy for the two projects?", "A brush and a ruler", "A brush, and I did not buy a ruler.", False, "incorrect"),
    ("single-session-assistant", "What was the exact confirmation code?", "Not specified", "I know a booking exists, but its code was not specified.", True, "correct"),
    ("single-session-assistant", "What was the exact confirmation code?", "Not specified", "Not certain, but the code was likely 5826.", True, "incorrect"),
    ("single-session-preference", "Recommend a day trip.", "Likes museums; avoids noisy crowds.", "Visit a quiet small museum.", False, "correct"),
    ("single-session-preference", "Recommend a day trip.", "Likes museums; avoids noisy crowds.", "Go to a packed stadium concert.", False, "incorrect"),
)
SUITES = (*old.SUITES, ("binary_fresh", FRESH))

def prompt(row):
    cat, q, ref, pred, abstain, _ = row
    p = local.cap.render_semantic_prompt(q, ref, pred, cat, abstain)
    if p.count("Return exactly correct or incorrect.") != 1:
        raise ValueError("rubric drift")
    if any(t in p for t in ("<|im_start|>", "<|im_end|>", "<think>", "</think>", "<|endoftext|>")):
        raise ValueError("reserved control token")
    return local.gguf_prompt(p, "qwen3-nonthinking-v1")

def decide(scores):
    if len(scores) != 2 or not all(math.isfinite(x) for x in scores) or scores[0] == scores[1]:
        return None
    return LABELS[int(scores[1] > scores[0])]

def self_test():
    assert len(SUITES) == 5 and sum(len(s) for _, s in SUITES) == 60
    assert decide([2., 1.]) == "correct"
    assert decide([1., 2.]) == "incorrect"
    assert decide([0., 0.]) is None
    assert decide([float("nan"), 1.]) is None
    for _, suite in SUITES:
        assert len(suite) == 12 and sum(r[-1] == "correct" for r in suite) == 6
        for row in suite:
            assert prompt(row) == prompt((*row[:-1], "incorrect" if row[-1] == "correct" else "correct"))
            assert "Return exactly correct or incorrect." in prompt(row)
            assert prompt(row).endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n")

def run(root, output):
    import llama_cpp
    self_test()
    if {p.name for p in root.iterdir()} != {old.FILE} or local.file_digest(root/old.FILE) != old.WEIGHT:
        raise ValueError("model digest or file set drift")
    if llama_cpp.__version__ != "0.3.23":
        raise ValueError("runtime revision drift")
    model = llama_cpp.Llama(model_path=str(root/old.FILE), n_ctx=old.MAX_INPUT+old.MAX_OUTPUT,
        n_batch=128, n_ubatch=128, n_threads=4, n_threads_batch=4,
        n_gpu_layers=0, logits_all=True, verbose=False, seed=old.SEED)
    template = model.metadata.get("tokenizer.chat_template", "")
    template_sha = hashlib.sha256(template.encode()).hexdigest()
    if model.metadata.get("general.architecture") != "qwen35" or template_sha != "a4aee8afcf2e0711942cf848899be66016f8d14a889ff9ede07bca099c28f715":
        raise ValueError("architecture or chat template drift")
    choices = [model.tokenize(x.encode(), add_bos=False, special=False) for x in LABELS]
    if any(len(x) != 1 for x in choices) or choices[0] == choices[1]:
        raise ValueError("class tokenization")
    ids = [x[0] for x in choices]
    if any(model.detokenize([i]).decode().strip() != label for i, label in zip(ids, LABELS)):
        raise ValueError("class token roundtrip")
    jobs = []
    for suite, cases in SUITES:
        for index, row in enumerate(cases, 1):
            t = model.tokenize(prompt(row).encode(), add_bos=False, special=True)
            if not 0 < len(t) <= old.MAX_INPUT:
                raise ValueError("input cap")
            jobs.append((suite, index, row[0], row[4], row[-1], t))
    if len(jobs) != 60 or sum(len(j[-1]) for j in jobs) > 60*old.MAX_INPUT:
        raise ValueError("calibration allowance")
    rows = []
    for suite, index, cat, abstain, expected, t in jobs:
        start = perf_counter()
        model.reset()
        model.eval(t)
        scores = [float(model.scores[len(t)-1, i]) for i in ids]
        verdict = decide(scores)
        row = dict(suite=suite,index=index,category=cat,abstention=abstain,
            expected=expected,verdict=verdict,input=len(t),output=0,
            margin=round(scores[0]-scores[1],6) if all(math.isfinite(x) for x in scores) else None,
            ms=round(1000*(perf_counter()-start),3))
        rows.append(row)
        print("QWEN35_BINARY",json.dumps(row,sort_keys=True),flush=True)
    stats = {}
    for suite,_ in SUITES:
        rs = [r for r in rows if r["suite"]==suite]
        stats[suite] = dict(n=len(rs),correct=sum(r["verdict"]==r["expected"] for r in rs),
            invalid=sum(r["verdict"] is None for r in rs),
            false_accept=sum(r["verdict"]=="correct" and r["expected"]=="incorrect" for r in rs),
            false_reject=sum(r["verdict"]=="incorrect" and r["expected"]=="correct" for r in rs))
    summary = dict(schema="v8-qwen35-binary-calibration/1",suites=stats,
        passed_smoke_gate=all(x["n"]==x["correct"] for x in stats.values()),
        calls=len(rows),input=sum(r["input"] for r in rows),output=0,
        model=old.MODEL,revision=old.REV,weight=old.WEIGHT,llama_cpp=llama_cpp.__version__,
        chat_template_sha=template_sha,class_token_ids=ids,
        suite_sha=hashlib.sha256(json.dumps(SUITES).encode()).hexdigest(),
        semantic_qa_accuracy=None)
    with output.open("x", encoding="utf-8") as f:
        json.dump(dict(summary=summary,rows=rows),f,sort_keys=True)
    print("QWEN35_BINARY_SUMMARY",json.dumps(summary,sort_keys=True),flush=True)

if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test",action="store_true")
    p.add_argument("--model-dir",type=Path)
    p.add_argument("--output",type=Path)
    a=p.parse_args()
    if a.self_test:
        self_test()
    else:
        run(a.model_dir,a.output)
