"""Offline contracts for the new matched 512-token capture, not QA gains."""
from collections import Counter
from copy import deepcopy
import unittest

from experiments.public_longmemeval import v8_active_qa as qa
from experiments.public_longmemeval import v8_premise_selection as selection
from experiments.public_longmemeval import v8_source_support_capture as capture
from experiments.public_longmemeval import v8_source_support_replay as replay


class TestSourceSupportCapture(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="case", question="What color did I choose?",
                      question_date="2024-06-02T00:00:00+00:00")
        self.rec = dict(case_id="case", sessions=[
            dict(source_id="s1", occurred_at="2024-05-01T00:00:00+00:00",
                 turns=[dict(role="user", content="I chose blue."),
                        dict(role="user", content="Correction: I chose teal.")]),
            dict(source_id="s2", occurred_at="2024-07-01T00:00:00+00:00",
                 turns=[dict(role="user", content="I chose amber.")])])
        self.events = []
        self.physical = Counter()

    def count(self, prompt):
        return len(prompt) // 3 + 1

    def predict(self, prompt):
        is_plan = selection.COMPACT_PLAN in prompt
        self.events.append("plan" if is_plan else "answer")
        if not is_plan:
            self.assertIn("freeze", self.events)
        raw = "invalid planner output" if is_plan else "1: blue"
        n = self.count(prompt)
        self.physical.update(calls=1,input=n,output=4)
        return raw,n,4

    def run_capture(self):
        return capture.capture_case(self.q, self.rec, self.count, self.predict,
                                    self.physical, lambda _: self.events.append("freeze"))

    def test_exact_shared_reader_and_plan_freeze(self):
        row = self.run_capture()
        self.assertEqual(self.events, ["plan","freeze","answer"])
        self.assertIsNone(row["plan"])
        self.assertEqual(row["arms"]["control"], row["arms"]["guided"])
        self.assertEqual(row["physical"]["calls"], 2)
        self.assertNotIn("amber", str(row))
        self.assertEqual(capture.validate_case(self.q,self.rec,row,self.count),row)

    def test_receipt_and_source_tampering(self):
        row = self.run_capture()
        bad = deepcopy(row)
        bad["physical"]["calls"] += 1
        with self.assertRaises(ValueError):
            capture.validate_case(self.q,self.rec,bad,self.count)
        bad = deepcopy(row)
        bad["arms"]["control"]["sealed"]["raw"] = "1: fake"
        with self.assertRaises(ValueError):
            capture.validate_case(self.q,self.rec,bad,self.count)

    def test_same_pool_and_512_cap(self):
        pool, arms = capture.orders(self.q,self.rec,None,self.count)
        self.assertEqual(set(arms["control"]["ranked"]),set(arms["guided"]["ranked"]))
        self.assertNotIn("s2.t0000",pool)
        self.assertTrue(all(a["prompt_tokens"] <= 512 for a in arms.values()))
        _, empty = capture.orders(self.q,self.rec,None,lambda _: 513)
        self.assertTrue(all(not a["packet"] for a in empty.values()))

    def test_review_uses_actual_frozen_response(self):
        row = self.run_capture()
        requests = []
        def classify(payload, axis):
            requests.append(payload)
            return True,"valid"
        results = capture.review_case(self.q,self.rec,row,classify)
        self.assertEqual(results["control"]["full"],"yes")
        self.assertEqual(results["guided"]["cited"],"yes")
        self.assertFalse(results["control"]["delivery_authorized"])
        self.assertTrue(all(p["answer"] == "blue" for p in requests))
        self.assertNotIn("amber",str(requests))

    def test_no_over_limit_dispatch(self):
        def blocked(_):
            self.fail("over-budget model dispatch")
        row = capture.capture_case(self.q,self.rec,lambda _: 513,blocked,
                                   self.physical,lambda _: None)
        self.assertEqual(row["physical"],dict(calls=0,input=0,output=0))
        self.assertEqual(row["planner"]["status"],"over_budget")
        self.assertIsNone(row["arms"]["control"]["sealed"])
