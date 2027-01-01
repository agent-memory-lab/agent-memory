"""R12-N3b planning and matched selection contracts (no model needed)."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from experiments.public_longmemeval import v8_premise_selection as selection
from experiments.public_longmemeval import v8_premise_shadow as shadow
from experiments.public_longmemeval.public_retrieval import BlindSession


class TestPremiseSelection(unittest.TestCase):
    def setUp(self):
        self.query = dict(question="Compare Alice and Bob's moves", case_id="dev",
                          question_date="2026-01-03T00:00:00+00:00")
        self.pool = {k: BlindSession(k, "2026-01-02T00:00:00+00:00", k)
                     for k in ("a", "b", "c")}
        self.raw = "Alice|destination|before date\nBob|destination|before date"

    def test_planner_question_only_and_meter(self):
        seen = []
        def predict(prompt):
            seen.append(prompt)
            return self.raw, 10, 5
        plan, receipt = selection.question_plan(self.query, lambda _: 10, predict)
        self.assertEqual(len(plan["premises"]), 2)
        self.assertNotIn("case_id", seen[0])
        self.assertNotIn('"a"', seen[0])
        self.assertEqual(receipt["calls"], 1)
        self.assertEqual(receipt["input"], 10)
        self.assertEqual(receipt["output"], 5)
        for raw in ("INVALID", "Alice|destination|", "a|b|c|d"):
            with self.subTest(raw=raw):
                p, rec = selection.question_plan(self.query, lambda _: 10,
                                                 lambda _: (raw, 10, 1))
                self.assertIsNone(p)
                self.assertEqual(rec["status"], "invalid")
        with self.assertRaisesRegex(ValueError, "physical receipt"):
            selection.question_plan(self.query, lambda _: 10, lambda _: (self.raw, 9, 1))

    def test_compact_plan_expands_only_explicit_subject_reuse(self):
        raw = "Alice|arrival|before date\n=|departure\nBob|arrival|after date"
        expanded = ("Alice|arrival|before date\nAlice|departure|-"
                    "\nBob|arrival|after date")
        self.assertEqual(selection.parse_compact_plan(raw),
                         selection.parse_plan(expanded))
        for bad in ("=|arrival", "Alice|", "Alice|arrival|", "Alice|arrival|=",
                    "Alice|arrival|before|after", "Alice|-", "-|arrival",
                    "Alice|arrival\n\nBob|arrival", "INVALID"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    selection.parse_compact_plan(bad)

    def test_compact_plan_opt_in_keeps_budget_and_binding(self):
        seen = []
        raw = "Alice|arrival|before date\n=|departure"
        def predict(prompt):
            seen.append(prompt)
            return raw, 10, 5
        plan, receipt = selection.question_plan(self.query, lambda _: 10,
                                                predict, planner_format="compact")
        self.assertEqual(len(shadow.bound_plan(self.query["question"],
                                               self.query["question_date"], plan)), 2)
        self.assertIn(selection.COMPACT_PLAN, seen[0])
        self.assertNotIn("case_id", seen[0])
        self.assertEqual((receipt["calls"], receipt["input"], receipt["output"]), (1, 10, 5))
        legacy, _ = selection.question_plan(self.query, lambda _: 10, predict)
        self.assertIsNone(legacy)
        self.assertIn(selection.PLAN, seen[1])
        invalid, rec = selection.question_plan(
            self.query, lambda _: 10, lambda _: ("INVALID", 10, selection.qa.OUTPUT),
            planner_format="compact")
        self.assertIsNone(invalid)
        self.assertEqual(rec["status"], "invalid")
        with self.assertRaises(ValueError):
            selection.question_plan(self.query, lambda _: 10,
                                    lambda _: (raw, 10, selection.qa.OUTPUT + 1),
                                    planner_format="compact")

    def test_compact_pair_invalid_falls_back_without_retry(self):
        fake = dict(calls=1, input=100, output=8, status="hypothesis")
        seen = []
        def predict(prompt):
            seen.append(prompt)
            return "=|arrival", 10, 5
        with patch.object(selection.qa, "bm25", return_value=["a"]), \
             patch.object(selection.qa, "pack", return_value=("a",)), \
             patch.object(selection.qa, "run_arm", new_callable=AsyncMock, return_value=fake) as run:
            result = asyncio.run(selection.run_pair(
                self.query, self.pool, lambda _: 10, predict, planner_format="compact"))
            self.assertEqual(len(seen), 1)
            self.assertIsNone(result["plan"])
            self.assertEqual(run.await_count, 1)
            self.assertTrue(result["shared_reader"])
            self.assertEqual(result["physical"], dict(calls=2, input=110, output=13))
            self.assertFalse(result["delivery_authorized"])

    def test_premise_rank_interleaves_and_rejects_drift(self):
        plan = shadow.plan(self.query["question"], self.query["question_date"],
                           lambda _: selection.parse_plan(self.raw))
        def rank(q, rows, limit):
            self.assertEqual({r.source_id for r in rows}, set(self.pool))
            return ["a", "c"] if q == self.query["question"] else (
                ["a"] if q.startswith("Alice") else ["b"])
        with patch.object(selection.qa, "bm25", side_effect=rank):
            self.assertEqual(selection.premise_order(self.query, self.pool, plan), ("a", "b", "c"))
            self.assertEqual(selection.premise_order(self.query, self.pool, None), ("a", "c"))
            with self.assertRaisesRegex(ValueError, "query mismatch"):
                selection.premise_order(dict(self.query, question="different"), self.pool, plan)

    def test_matched_accounting_and_shared_packet(self):
        fake = dict(calls=1, input=100, output=8, status="hypothesis")
        with patch.object(selection.qa, "bm25", return_value=["a"]), \
             patch.object(selection.qa, "pack", return_value=("a",)), \
             patch.object(selection.qa, "run_arm", new_callable=AsyncMock, return_value=fake) as run:
            result = asyncio.run(selection.run_pair(self.query, self.pool, lambda _: 10,
                                  lambda _: (self.raw, 10, 5)))
            self.assertEqual(run.await_count, 1)
            self.assertTrue(result["shared_reader"])
            self.assertEqual(result["physical"], dict(calls=2, input=110, output=13))
            self.assertEqual(result["logical"]["control"], result["logical"]["guided"])
            self.assertFalse(result["delivery_authorized"])
            self.assertIsNot(result["arms"]["control"], result["arms"]["guided"])

    def test_matched_distinct_packets_and_rotation(self):
        fake = dict(calls=1, input=100, output=8, status="hypothesis")
        with patch.object(selection.qa, "bm25", return_value=["a"]), \
             patch.object(selection, "premise_order", return_value=("b",)), \
             patch.object(selection.qa, "pack", side_effect=[("a",), ("b",)]), \
             patch.object(selection.qa, "run_arm", new_callable=AsyncMock, return_value=fake) as run:
            result = asyncio.run(selection.run_pair(self.query, self.pool, lambda _: 10,
                                  lambda _: (self.raw, 10, 5), guided_first=True))
            self.assertEqual(run.await_count, 2)
            self.assertEqual(run.await_args_list[0].kwargs["initial_order"], ("b",))
            self.assertEqual(result["physical"], dict(calls=3, input=210, output=21))
            self.assertFalse(result["shared_reader"])
