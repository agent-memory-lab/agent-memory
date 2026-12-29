import unittest
from collections import Counter

from experiments.public_longmemeval import v8_fixed_reader_14b_qa as candidate
from experiments.public_longmemeval import v8_fixed_reader_qa as fixed


class Reader14BTest(unittest.TestCase):
    def test_pins_are_distinct_and_legacy_default_unchanged(self):
        old = fixed.reader_pins(fixed.DEFAULT_SPEC)
        new = fixed.reader_pins(candidate.SPEC)
        self.assertEqual(old["schema"], "v8-fixed-reader-qa/1")
        self.assertEqual(old["weight_sha"], fixed.WEIGHT)
        self.assertFalse(fixed.DEFAULT_SPEC.direct)
        self.assertTrue(candidate.SPEC.direct)
        self.assertNotEqual(old["schema"], new["schema"])
        self.assertNotEqual(old["weight_sha"], new["weight_sha"])
        self.assertEqual(new["weight_sha"], "500a8806e85ee9c83f3ae08420295592451379b4f8cf2d0f41c15dffeb6b81f0")
        with self.assertRaises(ValueError):
            fixed.reader_pins(fixed.ReaderSpec("other", "x", "y", "z"))

    def test_probe_invalid_and_false_support_not_promoted(self):
        meter = Counter()
        def render(msg):
            return msg[0]["content"] + "|" + msg[1]["content"]
        def predict(prompt):
            meter.update(calls=1, input=100, output=3)
            return dict(raw="SUPPORTED|1", finish="stop", output=3, ms=1)
        result = candidate.probe(render, lambda _: 100, predict, meter, "template")
        self.assertGreater(result["false_support"], 0)
        self.assertFalse(result["capability_pass"])
        self.assertFalse(result["delivery_authorized"])
        self.assertEqual(result["usage"]["calls"], 8)

    def test_probe_budget_gate_precedes_all_model_calls(self):
        meter = Counter()
        def never(_):
            self.fail("over-budget probe invoked reader")
        with self.assertRaises(ValueError):
            candidate.probe(lambda m: m[0]["content"] + "|" + m[1]["content"],
                            lambda _: 513, never, meter, "template")
        self.assertFalse(meter)


if __name__ == "__main__":
    unittest.main()
