import unittest

from experiments.public_longmemeval import v8_fixed_reader_qa as fixed
from experiments.public_longmemeval import v8_source_support_batch as batch


class FixedReaderAlternateTest(unittest.TestCase):
    def test_native_message_unchanged(self):
        msg = [{"content":"system rules"}, {"content":"original evidence"}]
        self.assertEqual(fixed.native_prompt(msg, lambda m: "system rules|original evidence"), "system rules|original evidence")
        for value in ("system rules|changed", "original evidence|system rules", "system rules|original evidence|original evidence"):
            with self.assertRaises(ValueError):
                fixed.native_prompt(msg, lambda m: value)

    def test_oversize_never_invokes_reader(self):
        prompts = {"a": ({"original_prompt_sha256": "a"}, "prompt", 512),
                   "b": ({"original_prompt_sha256": "b"}, "oversize", 513)}
        calls = []
        def predict(p):
            calls.append(p)
            return dict(raw="ABSTAIN", finish="stop", output=1, ms=1)
        rows = fixed.collect(prompts, ["a", "b"], predict)
        fixed.verify_rows(rows, prompts, ["a", "b"])
        self.assertEqual(calls, ["prompt"])
        self.assertEqual(fixed.usage(rows), dict(calls=1, input=512, output=1))
        self.assertIsNone(rows[1]["raw"])
        rows[0]["prompt_sha256"] = "drift"
        with self.assertRaises(ValueError):
            fixed.verify_rows(rows, prompts, ["a", "b"])

    def test_single_arm_scoring_no_fictitious_pair(self):
        rows = [dict(case_id=str(i), abstain=False, arms={"alternate":
                 dict(proposal_status="absent", requests=dict(full=None, cited=None, correctness=None))})
                for i in range(25)]
        value = dict(schema="v8-support-judge-batch/1", shard=0, rows=rows, requests={},
                     cohort_sha="x", prediction_sha="y", reader_usage={})
        with self.assertRaises(ValueError):
            batch.validate(value)
        def never(*args):
            self.fail("no judge invocation for absent predictions")
        _, result = batch.evaluate(value, never, {}, arms=("alternate",))
        self.assertNotIn("paired", result)
        self.assertEqual(set(result["arms"]), {"alternate"})
        self.assertEqual(result["arms"]["alternate"]["strict_yes"], 0)


if __name__ == "__main__":
    unittest.main()
