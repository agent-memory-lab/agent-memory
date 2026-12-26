"""R12-K controlled retrieval/Reader contract, no real model or gold."""
from collections import Counter
import json
import unittest

from experiments.public_longmemeval import v8_retrieval_qa as k


class TestRetrievalQA(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="test", question="Alice plans", question_date="2026-03-01T00:00:00+00:00")
        self.record = dict(case_id="test", sessions=[
            dict(source_id="a", occurred_at="2026-01-01T00:00:00+00:00",
                 turns=[dict(role="user", content="Alice plans a trip.")]),
            dict(source_id="b", occurred_at="2026-02-01T00:00:00+00:00",
                 turns=[dict(role="user", content="Travel destination is Rome.")]),
            dict(source_id="c", occurred_at="2026-04-01T00:00:00+00:00",
                 turns=[dict(role="user", content="Alice plans a future trip.")]),
        ])
        self.physical = Counter()
        self.prompts = []

    def semantic(self, question, rows, depth):
        self.assertEqual(question, self.q["question"])
        self.assertEqual({r.source_id for r in rows}, {"a.t0000", "b.t0000"})
        self.assertEqual(depth, 64)
        return ["b.t0000", "a.t0000"]

    def rerank(self, question, rows):
        self.assertEqual({r.source_id for r in rows}, {"a.t0000", "b.t0000"})
        return [r.source_id for r in reversed(rows)]

    def count(self, prompt):
        return len(prompt) // 3 + 1

    def predict(self, prompt):
        self.prompts.append(prompt)
        n = self.count(prompt)
        self.physical.update(calls=1, input=n, output=5)
        return "1: Rome", n, 5

    def test_blind_same_pool_and_matched_reader(self):
        result = k.run_case(self.q, self.record, self.count, self.predict,
                            self.physical, self.semantic, rerank=self.rerank,
                            limit=512, reverse=True)
        arms = result["arms"]
        self.assertEqual(arms["bm25"]["ranked"], ["a.t0000"])
        self.assertEqual(arms["e5"]["ranked"], ["b.t0000", "a.t0000"])
        self.assertEqual(arms["rrf"]["ranked"], ["a.t0000", "b.t0000"])
        self.assertEqual(arms["reranked"]["ranked"], ["b.t0000", "a.t0000"])
        self.assertEqual(self.physical["calls"], 4)
        self.assertEqual(result["usage"], self.physical)
        self.assertEqual(result["delivery_status"], "partial")
        for arm in arms.values():
            self.assertLessEqual(arm["prompt_tokens"], 512)
            self.assertEqual(arm["proposal"]["input"], arm["prompt_tokens"])
        bodies = [json.loads(p.split("<|im_start|>user\n")[1].split("<|im_end|>")[0])
                  for p in self.prompts]
        self.assertTrue(all(b["question"] == self.q["question"] for b in bodies))
        self.assertTrue(all("future trip" not in p for p in self.prompts))

    def test_reject_future_duplicate_and_changed_rerank_pool_before_generation(self):
        for invalid in (["c.t0000"], ["a.t0000", "a.t0000"], ["unknown"]):
            with self.assertRaises(ValueError):
                k.run_case(self.q, self.record, self.count, self.predict,
                           self.physical, lambda *args: invalid)
        with self.assertRaises(ValueError):
            k.run_case(self.q, self.record, self.count, self.predict,
                       self.physical, self.semantic, rerank=lambda *args: ["a.t0000"])
        self.assertEqual(self.physical["calls"], 0)

    def test_budget_and_receipt_fail_closed(self):
        result = k.run_case(self.q, self.record, lambda _: 257, self.predict,
                            self.physical, self.semantic, limit=256)
        self.assertTrue(all(a["packet_status"] == "over_budget" and a["proposal"] is None
                            for a in result["arms"].values()))
        self.assertEqual(self.physical["calls"], 0)
        with self.assertRaises(ValueError):
            k.run_case(self.q, self.record, self.count, self.predict,
                       self.physical, self.semantic, max_calls=2)
        self.assertEqual(self.physical["calls"], 0)
        with self.assertRaises(ValueError):
            k.run_case(self.q, self.record, self.count,
                       lambda p: ("ABSTAIN", self.count(p), 1),
                       self.physical, self.semantic)
