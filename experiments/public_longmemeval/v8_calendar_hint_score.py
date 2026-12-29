"""Score only changed calendar-hint requests with the unchanged independent rubric."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from . import v8_source_support_batch as batch
from . import v8_source_support_probe as support


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("batch", type=Path)
    p.add_argument("digest")
    p.add_argument("upstream", type=Path)
    p.add_argument("weights", type=Path)
    a = p.parse_args()
    raw = a.batch.read_bytes()
    batch.require(sha256(raw).hexdigest() == a.digest)
    data = json.loads(raw)
    requests = batch.validate(data, arms=("alternate",))
    batch.require(len(requests) <= 75)
    from . import v8_gpt_oss_obligation_judge as runner
    from . import v8_gpt_oss_official_probe as official
    batch.require(runner.WEIGHT == support.WEIGHT)
    policy = official.load_prompt(a.upstream)
    def prompt_builder(payload, axis):
        return support.payload(payload, axis) if axis == support.AXIS else official.build_payload(policy, payload, axis)
    classify, usage = runner.open_classifier(a.weights, batch.MAX_CALLS, prompt_builder, case_sensitive=False)
    rows, result = batch.evaluate(data, classify, usage, arms=("alternate",))
    eligible = [r for r in rows if r["arms"]["alternate"]["calendar_status"] == "eligible"]
    result["eligible"] = dict(n=len(eligible),
        strict_yes=sum(r["arms"]["alternate"]["strict"] == "yes" for r in eligible),
        supported_correct=sum(r["arms"]["alternate"]["supported_correct"] for r in eligible),
        unresolved=sum(r["arms"]["alternate"]["strict"] == "unresolved" for r in eligible),
        wrong_refusal=sum(not r["abstain"] and r["arms"]["alternate"]["proposal_status"] == "abstain" for r in eligible),
        wrong_answer_on_refusal=sum(r["abstain"] and r["arms"]["alternate"]["proposal_status"] == "hypothesis" for r in eligible))
    result["all_rows_include_not_run"] = True
    for r in rows:
        print("CALENDAR_HINT_VERDICT", support.canonical(r), flush=True)
    print("CALENDAR_HINT_RESULT", support.canonical(result), flush=True)


if __name__ == "__main__":
    main()
