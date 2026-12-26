"""R12-J isolated collector and evaluator contracts; no model inference."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from experiments.public_longmemeval import v8_reader_oracle_notes as driver
from experiments.public_longmemeval.tests import test_v8_reader_oracle_qa as fixtures


class TestOracleNotes(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.TestOracleDirect()
        self.f.setUp()
        self.plan = self.f.plan()

    def collect(self, count=lambda _: 100):
        f = self.f
        def predict(prompt):
            f.prompts.append(prompt)
            n = count(prompt)
            f.physical.update(calls=1, input=n, output=4)
            raw = '[[1,"Friday"]]' if driver.notes.NOTE in prompt else "1: Friday"
            return raw, n, 4
        with patch.object(driver.qa, "projection", side_effect=f.pool):
            return driver.collect(f.queries, f.corpus, self.plan, count, predict, f.physical)

    def evaluate(self, seal):
        f = self.f
        with patch.object(driver.original, "labelled_turn_ids", side_effect=f.labelled), \
             patch.object(driver.original, "_visible", side_effect=lambda g: set(f.pool(f.data.index(g), None))):
            return driver.evaluate(seal, self.plan, set(f.keys), f.data, f.judge)

    def test_matched_caps_and_private_scoring(self):
        seal = self.collect()
        self.assertEqual(seal["usage"]["calls"], 164)
        self.assertEqual(len(self.f.prompts), 164)
        self.assertTrue(all("GOLD_ONLY" not in p for p in self.f.prompts))
        self.assertIn(driver.notes.NOTE, self.f.prompts[2])
        self.assertIn(driver.notes.NOTE, self.f.prompts[4])
        rows = self.evaluate(seal)
        self.assertEqual(len(self.f.judge_calls), 41)
        result = driver.summarize(rows, seal["usage"], {"requested": 41})
        self.assertEqual(result["arms"]["notes"]["diagnostic_verdicts"]["yes"], 41)
        self.assertIsNone(result["qa_accuracy"])
        self.assertNotIn("Friday", json.dumps(rows))

    def test_extra_template_budget_is_zero_call_not_refusal(self):
        seal = self.collect(lambda p: 1025 if driver.notes.NOTE in p else 100)
        self.assertEqual(seal["usage"]["calls"], 0)
        self.assertEqual(sum(r["status"] == "over_budget" for r in seal["rows"]), 41)
        rows = self.evaluate(seal)
        self.assertEqual(len(self.f.judge_calls), 0)
        self.assertTrue(all(not r["arms"] for r in rows))

    def test_receipt_tampering_rejected_before_judging(self):
        seal = self.collect()
        forged = deepcopy(seal)
        next(r for r in forged["rows"] if r["status"] == "ready")["arms"]["notes"]["first"]["input"] += 1
        with self.assertRaises(ValueError):
            self.evaluate(forged)
        self.assertEqual(self.f.judge_calls, [])
