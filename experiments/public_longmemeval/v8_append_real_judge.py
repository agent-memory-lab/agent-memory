"""Expanded-input diagnostic; not comparable to the historical 768 judge."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from . import v8_append_long_judge_runtime as runner
from . import v8_gpt_oss_official_probe as official
from . import v8_source_support_batch as batch
from . import v8_source_support_probe as support


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("digest")
    parser.add_argument("upstream", type=Path)
    parser.add_argument("weights", type=Path)
    args = parser.parse_args()
    raw = args.batch.read_bytes()
    batch.require(sha256(raw).hexdigest() == args.digest)
    value = json.loads(raw)
    batch.validate(value)
    batch.require(all(r.get("experiment") == "R12-R10k"
                      and r.get("arm_mapping") == {"control": "direct", "guided": "append"}
                      for r in value["rows"]))
    batch.require(runner.WEIGHT == support.WEIGHT and runner.MAX_INPUT == 3072)
    policy = official.load_prompt(args.upstream)
    def prompt_builder(p, axis):
        return support.payload(p, axis) if axis == support.AXIS else official.build_payload(policy, p, axis)
    classify, usage = runner.open_classifier(args.weights, batch.MAX_CALLS, prompt_builder,
                                              case_sensitive=False)
    rows, result = batch.evaluate(value, classify, usage, max_input=runner.MAX_INPUT)
    for r in rows:
        print("APPEND_REAL_VERDICT", support.canonical(r), flush=True)
    result.update(experiment="R12-R10k", judge_input_limit=runner.MAX_INPUT,
                  judge_output_limit=runner.MAX_OUTPUT,
                  comparable_to_historical_768=False, formal_gate=False)
    for name in batch.ARMS:
        result["arms"][name]["unresolved_views"] = {
            v: sum(bool(r["arms"][name]["views"][v]
                        and r["arms"][name]["views"][v]["verdict"] == "unresolved") for r in rows)
            for v in batch.VIEWS}
    print("APPEND_REAL_RESULT", support.canonical(result), flush=True)


if __name__ == "__main__":
    main()
