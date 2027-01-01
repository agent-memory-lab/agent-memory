"""Isolated oracle-direct QA contract regression; no real inference."""
from collections import Counter
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from experiments.public_longmemeval import v8_reader_oracle_qa as driver
from experiments.public_longmemeval import v8_reader_diagnostic as probe
from experiments.public_longmemeval.public_retrieval import BlindSession


class TestOracleDirect(unittest.TestCase):
    def setUp(self):
        self.data = [dict(question_id=f"q{i}" + ("_abs" if i >= 44 else ""),
                          question_type="test", question="When?", answer="GOLD_ONLY")
                     for i in range(50)]
        self.keys = ["case-" + driver.original.stable(g["question_id"])[:24] for g in self.data]
        self.queries = {k: dict(case_id=k, question="When?",
                        question_date="2026-03-01T00:00:00+00:00") for k in self.keys}
        self.corpus = {k: i for i, k in enumerate(self.keys)}
        self.physical = Counter()
        self.prompts = []
        self.judge_calls = []

    def labelled(self, raw):
        i = self.data.index(raw)
        return ({"a", "b"} if i < 35 else {"a"}), 0

    def pool(self, i, _):
        rows = {"a": BlindSession("a", "2026-02-01T00:00:00+00:00", "user: Friday")}
        if i >= 3:
            rows["b"] = BlindSession("b", "2026-02-02T00:00:00+00:00", "user: Monday")
        return rows

    def predict(self, prompt):
        self.prompts.append(prompt)
        self.physical.update(calls=1, input=len(prompt), output=4)
        return "1: Friday", len(prompt), 4

    def judge(self, args, axis):
        self.judge_calls.append((args, axis))
        return True, "valid"

    def plan(self):
        with patch.object(driver.original, "labelled_turn_ids", side_effect=self.labelled):
            return driver.coordinate_plan(self.data, set(self.keys))

    def collect(self, plan, count=len, predict=None):
        with patch.object(driver.qa, "projection", side_effect=self.pool):
            return driver.collect(self.queries, self.corpus, plan, count,
                                  predict or self.predict, self.physical)

    def evaluate(self, seal, plan):
        with patch.object(driver.original, "labelled_turn_ids", side_effect=self.labelled), \
             patch.object(driver.original, "_visible", side_effect=lambda g: set(self.pool(self.data.index(g), None))):
            return driver.evaluate(seal, plan, set(self.keys), self.data, self.judge)

    def test_exact_cohort_no_refusal_or_gold_and_direct_only(self):
        plan = self.plan()
        self.assertNotIn("GOLD_ONLY", json.dumps(plan))
        self.assertTrue(set(plan["required"]).isdisjoint(self.keys[44:]))
        self.assertEqual(len(plan["required"]), 44)
        seal = self.collect(plan)
        self.assertEqual(seal["usage"]["calls"], 41)
        self.assertEqual(len(self.prompts), 41)
        self.assertTrue(all(probe.GUIDED not in p and "GOLD_ONLY" not in p for p in self.prompts))
        self.assertEqual(sum(r["status"] == "not_visible" for r in seal["rows"]), 3)
        rows = self.evaluate(seal, plan)
        self.assertEqual(len(self.judge_calls), 41)
        summary = driver.summarize(rows, seal["usage"], {"requested": 41})
        self.assertEqual(summary["diagnostic_yes_eligible"], 41)
        self.assertEqual(summary["excluded_refusal"], 6)
        self.assertIsNone(summary["qa_accuracy"])
        self.assertNotIn("Friday", json.dumps(rows))

    def test_preflight_drift_stops_before_generation(self):
        plan = self.plan()
        with self.assertRaises(ValueError):
            self.collect(plan, count=lambda _: driver.qa.INPUT + 1)
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.physical["calls"], 0)

    def test_bad_receipt_or_forged_packet_fails_closed(self):
        plan = self.plan()
        def bad(prompt):
            self.prompts.append(prompt)
            return "1: Friday", len(prompt), 4
        with self.assertRaises(ValueError):
            self.collect(plan, predict=bad)
        self.assertEqual(len(self.prompts), 1)
        seal = self.collect(plan)
        forged = deepcopy(seal)
        next(r for r in forged["rows"] if r["status"] == "ready")["packet"] = ["outside"]
        with self.assertRaises(ValueError):
            self.evaluate(forged, plan)
        self.assertEqual(self.judge_calls, [])
