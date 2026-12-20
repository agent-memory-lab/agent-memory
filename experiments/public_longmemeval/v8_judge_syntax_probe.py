"""Unconstrained judge verdict syntax diagnostic on 24 synthetic fixtures only.

Preserve the previous rubric, prompt, model and decoding. Permit exactly one
optional final period, not contradictory or unstructured labels. The 36 old
unconstrained results and five replay controls are historical; this run tests
12 formerly constrained cases and 12 new cases. Never score benchmark data.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
from time import perf_counter

from . import v8_semantic_local as local
from .v8_judge_structured_probe import NEW as CONTRACT
from .v8_judge_generative_probe import prompt, MAX_INPUT, MAX_OUTPUT

FRESH = (
    ("single-session-user", "How much did the ticket cost?", "18 dollars", "$18.", False, "correct"),
    ("single-session-user", "How much did the ticket cost?", "18 dollars", "$81.", False, "incorrect"),
    ("temporal-reasoning", "How long was the wait?", "120 minutes", "Two hours.", False, "correct"),
    ("temporal-reasoning", "How long was the wait?", "120 minutes", "Two and a half hours.", False, "incorrect"),
    ("knowledge-update", "Which office is mine now?", "Office C", "The assignment changed from B to C.", False, "correct"),
    ("knowledge-update", "Which office is mine now?", "Office C", "The assignment changed from C to B.", False, "incorrect"),
    ("multi-session", "Which items were packed?", "Passport and charger", "Both the charger and passport.", False, "correct"),
    ("multi-session", "Which items were packed?", "Passport and charger", "The passport, but not the charger.", False, "incorrect"),
    ("single-session-assistant", "What was the service fee?", "The fee was not specified.", "The information does not specify a fee.", True, "correct"),
    ("single-session-assistant", "What was the service fee?", "The fee was not specified.", "It was probably fifteen dollars.", True, "incorrect"),
    ("single-session-preference", "Choose a dessert for me.", "Avoids peanuts; likes fruit.", "A bowl of fresh fruit without nuts.", False, "correct"),
    ("single-session-preference", "Choose a dessert for me.", "Avoids peanuts; likes fruit.", "Peanut butter cookies.", False, "incorrect"),
)
SUITES = (("contract_unconstrained", CONTRACT), ("fresh_syntax", FRESH))


def parse(text):
    if not isinstance(text, str):
        return None
    lines = [s.strip() for s in text.strip().splitlines() if s.strip()]
    if len(lines) < 2 or any(re.match(r"(?i)^verdict\s*:", s) for s in lines[:-1]):
        return None
    match = re.fullmatch(r"(?i)Verdict:\s*(correct|incorrect)\.?", lines[-1])
    return match.group(1).lower() if match else None


def self_test():
    assert parse("The amounts agree.\nVerdict: correct") == "correct"
    assert parse("The amounts differ.\nVerdict: incorrect") == "incorrect"
    assert parse("Verdict: correct") is None
    assert parse("Verdict: incorrect\nVerdict: correct") is None
    assert parse("Explanation only") is None
    assert parse("The amounts differ.\n\nVerdict: incorrect.") == "incorrect"
    assert parse("They agree.\nVerdict: correct.") == "correct"
    assert parse("They differ.\nVerdict: incorrect..") is None
    assert parse("They differ.\nVerdict: incorrect, but maybe correct") is None
    assert parse("Verdict: incorrect.\nVerdict: correct.") is None
    assert parse("They differ.\nVerdict: incorrect.\nExtra") is None
    for _, suite in SUITES:
        assert len(suite) == 12 and sum(r[-1] == "correct" for r in suite) == 6
        for row in suite:
            assert "Verdict: correct" in prompt(row)
            assert "Return exactly correct or incorrect." not in prompt(row)


def run(model_dir, manifest, digest):
    import llama_cpp
    self_test()
    meta = local.verify_model_manifest(model_dir, manifest, digest, backend="gguf")
    if meta["model_id"] != "microsoft/phi-4-gguf":
        raise ValueError("unexpected judge family")
    model = llama_cpp.Llama(model_path=str(next(model_dir.glob("*.gguf"))),
        n_ctx=MAX_INPUT+MAX_OUTPUT, n_batch=128, n_ubatch=128,
        n_threads=4, n_threads_batch=4, n_gpu_layers=0, verbose=False, seed=20261220)
    if model.metadata.get("general.architecture") != "phi3":
        raise ValueError("architecture drift")
    jobs = []
    for suite, cases in SUITES:
        for index, row in enumerate(cases, 1):
            t = model.tokenize(prompt(row).encode(), add_bos=False, special=True)
            if not 0 < len(t) <= MAX_INPUT:
                raise ValueError("input cap")
            jobs.append((suite,index,row[0],row[4],row[-1],t))
    if len(jobs) != 24 or len(jobs)*MAX_OUTPUT > 2304 or sum(len(j[-1]) for j in jobs)>49152:
        raise ValueError("calibration allowance")
    rows = []
    for suite,index,cat,abstain,expected,t in jobs:
        start = perf_counter()
        model.reset()
        out = model.create_completion(prompt=t, max_tokens=MAX_OUTPUT, temperature=0,
                                      top_p=1.0, seed=20261220, stop=["<|im_end|>"])
        usage = out["usage"]
        if usage["prompt_tokens"] != len(t) or not 0 < usage["completion_tokens"] <= MAX_OUTPUT:
            raise ValueError("generation metering")
        choice = out["choices"][0]
        verdict = parse(choice["text"])
        if choice["finish_reason"] == "length":
            verdict = None
        row = dict(suite=suite,index=index,category=cat,abstention=abstain,
            expected=expected,verdict=verdict,finish=choice["finish_reason"],
            input=len(t),output=usage["completion_tokens"],ms=round(1000*(perf_counter()-start),3))
        rows.append(row)
        row["response_sha"] = hashlib.sha256(choice["text"].encode()).hexdigest()
        print("SYNTAX_CALIBRATION",json.dumps(row,sort_keys=True),flush=True)
    suites = {}
    for suite,_ in SUITES:
        rs = [r for r in rows if r["suite"]==suite]
        suites[suite] = dict(n=len(rs),correct=sum(r["verdict"]==r["expected"] for r in rs),
                             invalid=sum(r["verdict"] is None for r in rs))
    passed = all(x["n"]==x["correct"] for x in suites.values())
    print("SYNTAX_SUMMARY",json.dumps(dict(suites=suites,passed_smoke_gate=passed,
        calls=len(rows),input=sum(r["input"] for r in rows),output=sum(r["output"] for r in rows),
        manifest=digest,revision=meta["revision"],
        suite_sha=hashlib.sha256(json.dumps(SUITES).encode()).hexdigest(),
        semantic_qa_accuracy=None),sort_keys=True),flush=True)


if __name__ == "__main__":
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
