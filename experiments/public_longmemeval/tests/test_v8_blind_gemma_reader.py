from unittest import TestCase
from experiments.public_longmemeval.v8_blind_gemma_reader import read_case, validate


class BlindGemmaReaderTests(TestCase):
    def read(self, n=256, out=7, inp=None, spans=1, prompt="p"):
        def predict(p, cap):
            self.assertEqual((p, cap), ("p", 256))
            return "1: answer", n if inp is None else inp, out
        return read_case(prompt, spans, lambda _: n, predict,
                         lambda text, count: ("hypothesis", "answer", [1]),
                         blocked="over_budget")

    def test_exact_cap(self):
        r = self.read()
        self.assertEqual((r["input"], r["calls"], r["answer"], r["cited"]),
                         (256, 1, "answer", 1))

    def test_over_budget_never_calls(self):
        r = read_case("p", 1, lambda _: 257, None, None, blocked="ready")
        self.assertEqual((r["calls"], r["input"], r["status"]),
                         (0, 0, "alternate_over_budget"))

    def test_frozen_empty_never_calls(self):
        r = read_case(None, 0, None, None, None, blocked="over_budget")
        self.assertFalse(r["baseline_ready"])
        self.assertEqual((r["calls"], r["answer"]), (0, ""))

    def test_missing_spans_refuses(self):
        with self.assertRaisesRegex(ValueError, "without frozen evidence"):
            self.read(spans=0)

    def test_truncation_not_accepted(self):
        r = self.read(out=48)
        self.assertEqual((r["status"], r["answer"], r["cited"]), ("limit", "", 0))

    def test_bad_receipt(self):
        with self.assertRaisesRegex(ValueError, "receipt drift"):
            self.read(inp=255)

    def test_meter_and_cohort(self):
        rows = [dict(case_id=str(i), **(self.read() if i < 20 else
                read_case(None, 0, None, None, None, blocked="over_budget")))
                for i in range(50)]
        validate(rows, dict(calls=20, input=5120, output=140))
        with self.assertRaisesRegex(ValueError, "meter drift"):
            validate(rows, dict(calls=19, input=5120, output=140))
        with self.assertRaisesRegex(ValueError, "cohort drift"):
            validate(rows[:-1], dict(calls=20, input=5120, output=140))
