"""R12-R10a: distinct pinned 14B reader and independent authored premise probe.

Fixed packet QA is diagnostic, not a memory mechanism or formal SOTA result.
The authored probe is reported separately, never used to choose development IDs.
"""
import json
from pathlib import Path
import sys

from . import v8_fixed_reader_qa as fixed
from . import v8_premise_verifier_probe as verifier

SPEC = fixed.QWEN14B_SPEC


def probe(render, count, predict, meter, template):
    cases = verifier.authored_cases()
    fixed.require(len(cases) == 8 and not any(meter.values()))
    plans = []
    for case in cases:
        req = verifier.request(case)
        prompt = fixed.native_prompt(verifier.messages(req, compact=True), render)
        n = count(prompt)
        fixed.require(type(n) is int and 0 < n <= fixed.INPUT)
        plans.append((case, req, prompt, n))
    result = []
    for case, req, prompt, n in plans:
        rec = predict(prompt)
        state, cited = "invalid", ()
        if rec["finish"] == "stop":
            try:
                state, cited, _ = verifier.parse(req, rec["raw"])
            except ValueError:
                pass
        expected, sources = case[-2:]
        row = dict(case=case[0], expected=expected, observed=state,
                   witness_match=set(cited) == set(sources),
                   correct=state == expected and set(cited) == set(sources),
                   input=n, output=rec["output"], prompt_sha256=fixed.fixed.digest(prompt))
        result.append(row)
        print("R10_PREMISE_CASE", json.dumps(row, sort_keys=True), flush=True)
    fixed.require(dict(meter) == dict(calls=8, input=sum(r["input"] for r in result),
                                     output=sum(r["output"] for r in result)))
    correct = sum(r["correct"] for r in result)
    false_support = sum(r["observed"] == "supported" and r["expected"] != "supported" for r in result)
    invalid = sum(r["observed"] == "invalid" for r in result)
    summary = dict(fixed.reader_pins(SPEC), template_sha=template, usage=dict(meter),
                   correct=correct, false_support=false_support, invalid=invalid,
                   capability_pass=correct == 8 and false_support == 0 and invalid == 0,
                   formal_gate=False, qa_accuracy=None, entailment_verified=False,
                   delivery_authorized=False)
    print("R10_PREMISE_RESULT", json.dumps(summary, sort_keys=True), flush=True)
    return summary


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "probe":
        if len(sys.argv) != 3:
            raise SystemExit("usage: probe PINNED_GGUF")
        probe(*fixed.open_reader(Path(sys.argv[2]), 8, spec=SPEC))
    else:
        fixed.main(SPEC)
