"""Offline regression for development-only oracle feasibility."""
import unittest
from unittest.mock import patch

from experiments.public_longmemeval import v8_reader_oracle_preflight as oracle
from experiments.public_longmemeval import v8_active_score as original
from experiments.public_longmemeval import v8_active_qa as qa
from experiments.public_longmemeval.public_retrieval import BlindSession


class TestOraclePreflight(unittest.TestCase):
    def setUp(self):
        self.data = [{"question_id": ("q" + str(i) + ("_abs" if i >= 44 else ""))}
                     for i in range(50)]
        self.keys = ["case-" + original.stable(g["question_id"])[:24] for g in self.data]
        self.q = dict(case_id="case-test", question="When?",
                      question_date="2026-03-01T00:00:00+00:00")
        self.pool = {
            "a": BlindSession("a", "2026-02-01T00:00:00+00:00", "user: Friday"),
            "b": BlindSession("b", "2026-02-02T00:00:00+00:00", "user: Monday"),
            "future": BlindSession("future", "2026-04-01T00:00:00+00:00", "user: Sunday"),
        }

    def labels(self, raw):
        i = int(raw["question_id"][1:])
        return ({"a", "b"} if i < 35 else {"a"}, 0)

    def test_exact_packet_visibility_and_budget(self):
        self.assertEqual(oracle.measure_packet(self.q, self.pool, None, len),
                         {"status": "excluded_refusal"})
        for key in ("missing", "future"):
            self.assertEqual(oracle.measure_packet(self.q, self.pool, {key}, len),
                             {"status": "not_visible"})
        a = oracle.measure_packet(self.q, self.pool, {"a", "b"}, lambda _: 1025)
        self.assertEqual(a["status"], "over_budget")
        self.assertEqual(a["input"], {"direct": 1025, "guided": 1025})
        with self.assertRaises(ValueError):
            oracle.measure_packet(self.q, self.pool, set(), len)

    def test_fixed_cohort_and_no_label_exports(self):
        queries = {k: dict(self.q, case_id=k) for k in self.keys}
        corpus = {k: {} for k in self.keys}
        with patch.object(original, "labelled_turn_ids", side_effect=self.labels), \
             patch.object(qa, "projection", return_value=self.pool) as projection:
            result = oracle.preflight(queries, corpus, self.data + [{"question_id": "holdout"}],
                                      lambda _: 512)
            self.assertEqual(projection.call_count, 44)
            self.assertEqual(result["status"], {"ready": 44, "excluded_refusal": 6})
            self.assertEqual(result["both_fit"], {"256": 0, "512": 44, "1024": 44})
            self.assertEqual(result["reader_calls"], 0)
            self.assertIsNone(result["qa_accuracy"])
            self.assertNotIn("case_id", str(result))
            with self.assertRaises(ValueError):
                oracle.coordinates(self.data[:-1], set(self.keys))
            with self.assertRaises(ValueError):
                oracle.coordinates(self.data + self.data[:1], set(self.keys))
