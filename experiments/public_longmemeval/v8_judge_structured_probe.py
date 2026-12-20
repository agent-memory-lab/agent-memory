"""Development-only diagnostic: constrain the output contract, not the verdict.

The previous explicit-verification run had 31 correct parseable verdicts and
five unparseable outputs. Reproduce those five controls with synthetic text
logged, then test grammar-constrained decoding on all 36 original cases plus
12 frozen new cases. No benchmark inputs or private predictions are loaded.
"""
import argparse
import hashlib
import json
from pathlib import Path
from time import perf_counter

from . import v8_judge_generative_probe as baseline
from . import v8_semantic_local as local

NEW = (
    ("single-session-user", "How much flour did I use?", "750 grams", "Three quarters of a kilogram.", False, "correct"),
    ("single-session-user", "How much flour did I use?", "750 grams", "75 grams.", False, "incorrect"),
    ("temporal-reasoning", "How many days elapsed?", "21 days", "Three weeks.", False, "correct"),
    ("temporal-reasoning", "How many days elapsed?", "21 days", "Two weeks.", False, "incorrect"),
    ("knowledge-update", "Which room is assigned now?", "Room 204", "Room 105 was the old room; the new assignment is 204.", False, "correct"),
    ("knowledge-update", "Which room is assigned now?", "Room 204", "Room 204 was the old room; the new assignment is 105.", False, "incorrect"),
    ("multi-session", "Which two tasks remain?", "Send the invoice and renew the permit", "Renew the permit and send the invoice.", False, "correct"),
    ("multi-session", "Which two tasks remain?", "Send the invoice and renew the permit", "Send the invoice; the permit is already renewed.", False, "incorrect"),
    ("single-session-assistant", "What was the warranty period?", "The warranty period was not stated.", "I cannot determine it from the information given.", True, "correct"),
    ("single-session-assistant", "What was the warranty period?", "The warranty period was not stated.", "It probably lasts two years, but I cannot be sure.", True, "incorrect"),
    ("single-session-preference", "Suggest a weekend activity.", "Likes museums; avoids noisy crowds.", "Visit a quiet small museum early in the morning.", False, "correct"),
    ("single-session-preference", "Suggest a weekend activity.", "Likes museums; avoids noisy crowds.", "Go to a packed concert because you love loud crowds.", False, "incorrect"),
)
SUITES = (*baseline.SUITES, ("new_contract", NEW))
# Known invalid outputs, selected for root-cause diagnosis only. All 48
# constrained cases are evaluated independently of the control outcomes.
CONTROLS = (("challenge", 6), ("challenge", 12), ("fresh", 4), ("fresh", 6), ("fresh", 12))
GRAMMAR = r'''
root ::= reason "\nVerdict: " ("correct" | "incorrect") "\n"?
reason ::= [^\r\n]{1,240}
'''
MAX_CALLS = 53
MAX_TOTAL_OUTPUT = 5088
MAX_TOTAL_INPUT = 108544


def self_test():
    baseline.self_test()
    assert len(NEW) == 12 and sum(x[-1] == "correct" for x in NEW) == 6
    assert sum(len(s) for _, s in SUITES) + len(CONTROLS) == MAX_CALLS
    assert MAX_CALLS * baseline.MAX_OUTPUT == MAX_TOTAL_OUTPUT
    assert MAX_CALLS * baseline.MAX_INPUT == MAX_TOTAL_INPUT
    assert baseline.parse("The amounts are equivalent.\nVerdict: correct") == "correct"
    assert baseline.parse("They differ.\nVerdict: incorrect") == "incorrect"
    assert baseline.parse("Verdict: correct") is None
    assert baseline.parse("A reason.\nVerdict: incorrect\nVerdict: correct") is None
    assert all("Verdict:" in baseline.prompt(r) for _, rows in SUITES for r in rows)


def run(model_dir, manifest, digest):
    import llama_cpp

    self_test()
    meta = local.verify_model_manifest(model_dir, manifest, digest, backend="gguf")
    if meta["model_id"] != "microsoft/phi-4-gguf":
        raise ValueError("unexpected judge family")
    model = llama_cpp.Llama(model_path=str(next(model_dir.glob("*.gguf"))),
        n_ctx=baseline.MAX_INPUT + baseline.MAX_OUTPUT, n_batch=128, n_ubatch=128,
        n_threads=4, n_threads_batch=4, n_gpu_layers=0, verbose=False, seed=20261220)
    if model.metadata.get("general.architecture") != "phi3":
        raise ValueError("architecture drift")

    def prepare(suite, index, row, mode):
        t = model.tokenize(baseline.prompt(row).encode(), add_bos=False, special=True)
        if not 0 < len(t) <= baseline.MAX_INPUT:
            raise ValueError("input cap")
        return (suite, index, row[0], row[4], row[-1], mode, t)

    lookup = dict(SUITES)
    jobs = [prepare(suite, i, lookup[suite][i-1], "control") for suite, i in CONTROLS]
    jobs += [prepare(suite, i, row, "structured")
             for suite, cases in SUITES for i, row in enumerate(cases, 1)]
    if len(jobs) != MAX_CALLS or sum(len(j[-1]) for j in jobs) > MAX_TOTAL_INPUT:
        raise ValueError("calibration allowance")
    # Compile before any model calls, then create a fresh grammar per completion.
    llama_cpp.LlamaGrammar.from_string(GRAMMAR, verbose=False)
    rows = []
    for suite, index, cat, abstain, expected, mode, t in jobs:
        grammar = (llama_cpp.LlamaGrammar.from_string(GRAMMAR, verbose=False)
                   if mode == "structured" else None)
        start = perf_counter()
        model.reset()
        out = model.create_completion(prompt=t, max_tokens=baseline.MAX_OUTPUT,
            temperature=0, top_p=1.0, seed=20261220, stop=["<|im_end|>"], grammar=grammar)
        usage = out["usage"]
        if usage["prompt_tokens"] != len(t) or not 0 < usage["completion_tokens"] <= baseline.MAX_OUTPUT:
            raise ValueError("generation metering")
        choice = out["choices"][0]
        raw = choice["text"]
        verdict = baseline.parse(raw) if choice["finish_reason"] != "length" else None
        row = dict(suite=suite, index=index, category=cat, abstention=abstain,
            expected=expected, verdict=verdict, finish=choice["finish_reason"],
            input=len(t), output=usage["completion_tokens"], mode=mode,
            ms=round(1000*(perf_counter()-start), 3),
            response_sha=hashlib.sha256(raw.encode()).hexdigest())
        # Only these fixed synthetic fixtures may emit raw text. Never use this
        # diagnostic module for real data or benchmark answers.
        if mode == "control" or verdict is None:
            row["synthetic_output"] = raw
        rows.append(row)
        print("STRUCTURED_CALIBRATION", json.dumps(row, sort_keys=True), flush=True)

    def totals(rs):
        return dict(n=len(rs), correct=sum(x["verdict"] == x["expected"] for x in rs),
                    invalid=sum(x["verdict"] is None for x in rs),
                    wrong=sum(x["verdict"] is not None and x["verdict"] != x["expected"] for x in rs),
                    input=sum(x["input"] for x in rs), output=sum(x["output"] for x in rs))

    suites = {suite: totals([x for x in rows if x["suite"] == suite and x["mode"] == "structured"])
              for suite, _ in SUITES}
    passed = all(x["n"] == x["correct"] for x in suites.values())
    print("STRUCTURED_SUMMARY", json.dumps(dict(
        suites=suites, control=totals([x for x in rows if x["mode"] == "control"]),
        passed_smoke_gate=passed, calls=len(rows), input=sum(x["input"] for x in rows),
        output=sum(x["output"] for x in rows), manifest=digest, revision=meta["revision"],
        suite_sha=hashlib.sha256(json.dumps(SUITES).encode()).hexdigest(),
        grammar_sha=hashlib.sha256(GRAMMAR.encode()).hexdigest(),
        semantic_qa_accuracy=None), sort_keys=True), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--self-test", action="store_true")
    p.add_argument("--model-dir", type=Path)
    p.add_argument("--manifest", type=Path)
    p.add_argument("--manifest-sha")
    a = p.parse_args()
    if a.self_test:
        self_test()
    else:
        run(a.model_dir, a.manifest, a.manifest_sha)
