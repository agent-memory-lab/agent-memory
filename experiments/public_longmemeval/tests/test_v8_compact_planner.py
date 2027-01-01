"""Compact-only diagnostic contracts; no model, labels or paid calls."""
from collections import Counter
from copy import deepcopy
import unittest
from unittest.mock import patch

from experiments.public_longmemeval import v8_compact_planner as probe


class TestCompactPlanner(unittest.TestCase):
    def setUp(self):
        self.keys = {f"case-{i:024x}" for i in range(50)}
        self.queries = {k: dict(case_id=k, question="Alice arrival?",
                               question_date="2026-01-03T00:00:00+00:00")
                        for k in self.keys}
        self.corpus = {k: {} for k in self.keys}
        self.meter, self.obs = Counter(), []

    def make(self, truncated=False, bad_receipt=False):
        def predict(prompt):
            self.assertNotIn("case_id", prompt)
            self.assertIn(probe.selection.COMPACT_PLAN, prompt)
            out = 64 if truncated else 4
            self.meter.update(calls=1, input=10, output=out)
            self.obs.append(dict(call_index=self.meter["calls"], input=10,
                                 output=out + int(bad_receipt),
                                 finish_reason="length" if truncated else "stop",
                                 adapter_discarded=truncated))
            return ("INVALID" if truncated else "Alice|arrival"), 10, out
        with patch.object(probe.qa, "projection", return_value={}), \
             patch.object(probe.qa, "bm25", return_value=[]), \
             patch.object(probe.qa, "pack", return_value=()):
            return probe.collect(self.queries, self.corpus, lambda _: 10,
                                 predict, self.meter, self.obs, self.keys)

    def test_only_one_compact_call_per_development_case(self):
        result = self.make()
        self.assertEqual(result["usage"], dict(calls=50, input=500, output=200))
        self.assertTrue(all(r["planner"]["status"] == "valid" for r in result["rows"]))
        self.assertFalse(result["formal_gate"])
        self.assertFalse(result["delivery_authorized"])
        wrong = deepcopy(result)
        wrong["rows"][0]["planner"]["prompt_sha256"] = "0"*64
        with self.assertRaises(ValueError):
            probe.validate(wrong, self.keys, self.queries)

    def test_truncation_not_valid_and_no_retry(self):
        result = self.make(truncated=True)
        self.assertEqual(result["usage"]["calls"], 50)
        self.assertTrue(all(r["plan"] is None and r["finish"] == "length"
                            and r["packets"]["control"] == r["packets"]["guided"]
                            for r in result["rows"]))

    def test_observer_receipt_must_match_physical_meter(self):
        with self.assertRaises(ValueError):
            self.make(bad_receipt=True)
        self.assertEqual(self.meter["calls"], 1)

    def test_seal_rejects_duplicate_and_unseen_source(self):
        result = self.make()
        wrong = deepcopy(result)
        wrong["rows"][1]["case_id"] = wrong["rows"][0]["case_id"]
        with self.assertRaises(ValueError):
            probe.validate(wrong, self.keys)
        wrong = deepcopy(result)
        wrong["rows"][0]["packets"]["guided"]["ids"] = ["unseen"]
        with self.assertRaises(ValueError):
            probe.validate(wrong, self.keys, self.queries, {k: set() for k in self.keys})
