"""Evaluate only the new Reader with the unchanged pinned independent rubric."""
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
    for r in rows:
        print("FIXED_READER_VERDICT", support.canonical(r), flush=True)
    print("FIXED_READER_RESULT", support.canonical(result), flush=True)


if __name__ == "__main__":
    main()
