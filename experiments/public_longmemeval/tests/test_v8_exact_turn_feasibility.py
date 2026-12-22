import unittest
from experiments.public_longmemeval.v8_exact_turn_feasibility import (
    exact_turn_ceiling, classify_delivery,
)


class ExactTurnFeasibility(unittest.TestCase):
    def test_complete_candidate_set_can_be_infeasible(self):
        r = exact_turn_ceiling(("a","b","d"), frozenset(("a","b")),
                               lambda s: 100 + 90 * len(s))
        self.assertEqual(r["status"], "whole_turn_sets_over_budget")
        self.assertEqual(r["min_full_input_tokens"], 280)
        self.assertEqual(r["max_full_turn_hits"], 1)
        self.assertEqual(r["evaluated_subsets"], 8)

    def test_exact_budget_and_selection_loss(self):
        r = exact_turn_ceiling(("a","b"), frozenset(("b",)),
                               lambda s: 100 + 156 * len(s))
        self.assertEqual(r["min_full_input_tokens"], 256)
        self.assertEqual(r["status"], "whole_turn_set_feasible")
        self.assertEqual(classify_delivery(r, full_complete=False, reader_called=False),
                         "feasible_but_not_sent")
        self.assertEqual(classify_delivery(r, full_complete=False, reader_called=True),
                         "feasible_but_incomplete")

    def test_not_assuming_token_monotonicity(self):
        # A serializer/tokenizer can change boundaries and source numbering.
        # This controlled counter deliberately makes a superset shorter.
        values = {(): 100, ("a",): 257, ("b",): 110, ("a","b"): 256}
        r = exact_turn_ceiling(("a","b"), frozenset(("a",)), values.__getitem__)
        self.assertEqual(r["status"], "whole_turn_set_feasible")
        self.assertEqual(r["min_full_input_tokens"], 256)

    def test_preserves_serialization_order_and_hides_witness(self):
        seen = []
        def measure(s):
            seen.append(s)
            return 100
        r = exact_turn_ceiling(("z","a"), frozenset(("z",)), measure)
        self.assertIn(("z","a"), seen)
        self.assertNotIn(("a","z"), seen)
        self.assertNotIn("z", str(r))
        self.assertNotIn("witness", r)

    def test_missing_candidate_separate_from_budget(self):
        r = exact_turn_ceiling(("a","b"), frozenset(("a","c")), lambda s: 100)
        self.assertEqual(r["status"], "candidate_missing")
        self.assertEqual(r["available"], 1)
        self.assertIsNone(r["min_full_input_tokens"])
        with self.assertRaises(ValueError):
            classify_delivery(r, full_complete=True, reader_called=True)

    def test_unsafe_renderer_not_budget_failure(self):
        r = exact_turn_ceiling(("a","b"), frozenset(("a",)),
                               lambda s: None if "a" in s else 80)
        self.assertEqual(r["status"], "no_renderable_full_turn_set")
        self.assertEqual(r["unrenderable_subsets"], 2)

    def test_full_delivery_observation_not_overridden_by_oracle(self):
        r = exact_turn_ceiling(("a","b"), frozenset(("a",)), lambda s: 300)
        self.assertEqual(classify_delivery(r, full_complete=True, reader_called=True),
                         "observed_full_delivery")
        with self.assertRaises(ValueError):
            classify_delivery(r, full_complete=True, reader_called=False)

    def test_bounds_and_types(self):
        for pool in (("x","x"), tuple(map(str,range(9))), ["a"], (False,)):
            with self.subTest(pool=pool), self.assertRaises(ValueError):
                exact_turn_ceiling(pool, frozenset(("a",)), lambda s: 1)
        for counter in (lambda s: True, lambda s: 0, lambda s: 1.5):
            with self.assertRaises(ValueError):
                exact_turn_ceiling(("a",), frozenset(("a",)), counter)
        with self.assertRaises(ValueError):
            exact_turn_ceiling(("a",), frozenset(), lambda s: 1)

    def test_full_top8_search_is_bounded(self):
        pool = tuple(map(str, range(8)))
        r = exact_turn_ceiling(pool, frozenset(pool), lambda s: 256)
        self.assertEqual(r["evaluated_subsets"], 256)
        self.assertEqual(r["max_full_turn_hits"], 8)
        self.assertEqual(r["renderable_full_turn_sets"], 1)


if __name__ == "__main__":
    unittest.main()
