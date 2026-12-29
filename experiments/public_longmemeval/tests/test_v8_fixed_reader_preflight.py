"""Fixed-reader preflight contracts; no model generation or QA claim."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from experiments.public_longmemeval import v8_fixed_reader_preflight as f


class FixedReaderTest(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="case", question="Which date?",
                      question_date="2024-06-02T00:00:00+00:00")
        self.r = dict(case_id="case")
        self.pool = {k: SimpleNamespace(occurred_at="2024-05-01", text=t)
                     for k, t in (("a", "user: first"), ("b", "assistant: second"))}
        self.count = lambda _: 100
        prompt = f.qa.prompt(f.qa.ANSWER, self.q, list(self.pool.values()))
        self.expected = dict(case_id="case", input=100, prompt_sha256=f.digest(prompt))

    def restore(self, order=("a", "b"), count=None, expected=None):
        with patch.object(f.qa, "projection", return_value=self.pool), \
             patch.object(f.qa, "bm25", return_value=order):
            return f.restore_case(self.q, self.r, count or self.count,
                                  expected or self.expected)

    def test_exact_packet_preserves_order_and_text(self):
        result = self.restore()
        self.assertEqual([x["source_id"] for x in result["evidence"]], ["a", "b"])
        self.assertEqual(result["evidence"][1]["text"], "assistant: second")
        self.assertEqual(result["original_prompt_sha256"], self.expected["prompt_sha256"])

    def test_order_and_content_drift_fail(self):
        with self.assertRaises(ValueError):
            self.restore(("b", "a"))
        self.pool["a"].text = "changed"
        with self.assertRaises(ValueError):
            self.restore()

    def test_count_or_case_drift_fail(self):
        with self.assertRaises(ValueError):
            self.restore(count=lambda _: 101)
        with self.assertRaises(ValueError):
            self.restore(expected=dict(self.expected, case_id="other"))
        with self.assertRaises(ValueError):
            f.restore_all({}, {}, self.count, {}, set())

    def test_receipt_projection_matches_official_cohort(self):
        cohort = f.shards.official_cohort()
        rows = f.read_receipts(cohort)
        self.assertEqual(len(rows), 50)
        self.assertEqual(sum(r["input"] for r in rows.values()), 24713)
        self.assertTrue(all(set(r) == {"case_id", "prompt_sha256", "input"} for r in rows.values()))
