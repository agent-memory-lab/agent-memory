import unittest
from types import SimpleNamespace
from experiments.public_longmemeval import v8_gap_projection as gap
from experiments.public_longmemeval import v8_protected_exchange as exchange


class ReviewFrontierTests(unittest.TestCase):
    def test_exhausted_scope_does_not_propose_impossible_review(self):
        rows = [dict(id="p", relations=dict(support=[], counter=[], uncertain=[], irrelevant=["a"]))]
        old = gap.project_relations(rows, ("a", "b"), ("a",), ("a",))
        self.assertEqual(old["premises"][0]["action"], "review_more")
        new = gap.project_relations(rows, ("a", "b"), ("a",), ("a",), reviewable_ids=("a",))
        self.assertEqual(new["premises"][0]["action"], "replan_review_scope")
        self.assertEqual(new["reviewable_remaining"], 0)
        self.assertEqual(new["outside_review_scope"], 1)
        self.assertFalse(new["delivery_authorized"])
        self.assertFalse(new["may_stop"])

    def test_reviewable_remaining_and_invalid_frontier(self):
        rows = [dict(id="p", relations=dict(support=[], counter=[], uncertain=[], irrelevant=["a"]))]
        r = gap.project_relations(rows, ("a", "b", "c"), ("a",), ("a",), reviewable_ids=("a", "b"))
        self.assertEqual(r["premises"][0]["action"], "review_more")
        self.assertEqual(r["reviewable_remaining"], 1)
        for invalid in (("b",), ("a", "a"), ("a", "x")):
            with self.assertRaisesRegex(ValueError, "invalid review frontier"):
                gap.project_relations(rows, ("a", "b"), ("a",), ("a",), reviewable_ids=invalid)

    def test_window_keeps_original_baseline_order_and_length_exclusion(self):
        pool = {k: SimpleNamespace(source_id=k, text=("x"*4097 if k=="b" else k))
                for k in ("a", "b", "c", "d")}
        self.assertEqual(exchange.review_window(pool, ("a", "b", "c", "d"), ("d",), cap=3), ("d", "a"))
        self.assertEqual(exchange.review_window(pool, ("a", "b", "c", "d"), ("d",), cap=4), ("d", "a", "c"))
        with self.assertRaises(ValueError):
            exchange.review_window(pool, ("a",), ("d",), cap=2)


if __name__ == "__main__":
    unittest.main()
