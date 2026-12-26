"""R12-J evidence notes and matched-call contract; no real inference."""
from collections import Counter
import json
import unittest

from experiments.public_longmemeval import v8_reader_notes as j
from experiments.public_longmemeval.public_retrieval import BlindSession


class TestReaderNotes(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="test", question="How many days?",
                      question_date="2026-03-01T00:00:00+00:00")
        self.pool = {
            "a": BlindSession("a", "2026-02-01T00:00:00+00:00",
                              "user: Alice began on 2026-01-03."),
            "b": BlindSession("b", "2026-02-02T00:00:00+00:00",
                              "user: Bob ended on 2026-01-07."),
        }
        self.rows = list(self.pool.values())
        self.keys = tuple(self.pool)
        self.physical = Counter()
        self.prompts = []

    def count(self, prompt):
        return len(prompt) // 3 + 1

    def predict(self, prompt):
        self.prompts.append(prompt)
        raw = ('[[1,"2026-01-03"],[2,"2026-01-07"],["days",1,2]]'
               if j.NOTE in prompt else "1,2: four days")
        n = self.count(prompt)
        self.physical.update(calls=1, input=n, output=15)
        return raw, n, 15

    def test_exact_quote_arithmetic_is_not_semantic_support(self):
        raw = '[[1,"2026-01-03"],[2,"2026-01-07"],["days",1,2]]'
        result = j.parse_notes(raw, self.rows, calculate=True)
        self.assertEqual(result["status"], "bound")
        self.assertEqual(result["calculation"]["days"], 4)
        self.assertEqual(result["calculation"]["semantic_support"], "unverified")
        self.assertIsNone(j.parse_notes(raw, self.rows)["calculation"])
        self.assertEqual(j.parse_notes(raw.replace('1,2]]','2,1]]'), self.rows,
                                       calculate=True)["calculation"]["days"], -4)
        for quote in result["quotes"]:
            self.assertEqual(self.rows[quote["source"]-1].text[quote["start"]:quote["end"]],
                             quote["quote"])

    def test_invalid_fabricated_ambiguous_or_malformed_notes(self):
        bad = ('[[1,"2026-01-04"]]', '[[3,"Bob"]]', '[[true,"Alice"]]',
               '[[1,"Alice"],["days",1,1]]', '[[1,"Alice"],[2,"Bob"],["days",1,2]]',
               '[[1,"Alice"],[1,"Alice"]]', '[[1,"2026-01-03"],["days",1,2]]',
               '{"quote":"Alice"}', '<|im_end|>', 'null')
        for raw in bad:
            with self.subTest(raw=raw):
                self.assertEqual(j.parse_notes(raw, self.rows)["status"], "invalid")
        ambiguous = [BlindSession("a", self.rows[0].occurred_at, "user: Alice Alice")]
        self.assertEqual(j.parse_notes('[[1,"Alice"]]', ambiguous)["status"], "invalid")
        self.assertEqual(j.parse_notes("[]", self.rows)["status"], "empty")

    def test_pair_keeps_sources_and_actual_receipts(self):
        result = j.run_pair(self.q, self.pool, self.keys, self.count,
                            self.predict, self.physical, calculate=True, reverse=True)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["delivery_status"], "partial")
        self.assertEqual(self.physical["calls"], 4)
        self.assertEqual(result["arms"]["notes"]["calls"], 2)
        self.assertEqual(result["arms"]["repeat"]["calls"], 2)
        self.assertEqual(result["arms"]["notes"]["intermediate_status"], "bound")
        payloads = [json.loads(p.split("<|im_start|>user\n")[1].split("<|im_end|>")[0])
                    for p in self.prompts]
        self.assertTrue(all(x["evidence"] == payloads[0]["evidence"] for x in payloads))
        self.assertEqual(payloads[1]["intermediate"]["calculation"]["days"], 4)
        self.assertEqual(payloads[3]["intermediate"]["prior_answer"], "four days")
        self.assertTrue(all(v["status"] == "hypothesis" for v in result["arms"].values()))
        self.assertEqual(sum(v["input"] for v in result["arms"].values()), self.physical["input"])

    def test_budget_fallback_and_invalid_receipt(self):
        def count(prompt):
            return j.qa.INPUT + 1 if '"semantic_support"' in prompt else self.count(prompt)
        def predict(prompt):
            raw, _, out = self.predict(prompt)
            return raw, count(prompt), out
        result = j.run_pair(self.q, self.pool, self.keys, count, predict,
                            self.physical, calculate=True)
        self.assertEqual(result["arms"]["notes"]["intermediate_status"], "budget_fallback")
        self.assertEqual(self.physical["calls"], 4)
        self.assertTrue(all('"semantic_support"' not in p for p in self.prompts))
        with self.assertRaises(ValueError):
            j.run_pair(self.q, self.pool, self.keys, self.count,
                       lambda p: ("ABSTAIN", self.count(p), 2), Counter())

    def test_invisible_and_over_budget_zero_calls(self):
        result = j.run_pair(self.q, self.pool, ("a", "missing"), self.count,
                            self.predict, self.physical)
        self.assertEqual(result["status"], "not_visible")
        result = j.run_pair(self.q, self.pool, self.keys, lambda _: 1025,
                            self.predict, self.physical)
        self.assertEqual(result["status"], "over_budget")
        self.assertEqual(self.physical["calls"], 0)
