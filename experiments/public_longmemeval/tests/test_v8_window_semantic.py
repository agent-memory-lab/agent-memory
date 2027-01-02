import unittest

from experiments.public_longmemeval import v8_window_semantic as semantic


class SemanticWindowContract(unittest.TestCase):
    def test_only_observed_whole_windows_and_exact_permutation(self):
        windows = {"a": {"text": "orchid", "session_id": "a"},
                   "b": {"text": "hotel", "session_id": "b"},
                   "c": {"text": "orchid hotel", "session_id": "c"}}
        ranked = {"a": [[0, 6]], "b": [[0, 5]], "c": [[0, 3]]}
        pool = semantic.whole_pool(windows, ranked, ranked)
        self.assertEqual(list(pool), ["a", "b"])
        self.assertEqual(semantic.checked_order(["b", "a"], pool), ("b", "a"))
        for order in (["a"], ["a", "a"], ["a", "c"], ["a", "b", "c"]):
            with self.assertRaises(ValueError):
                semantic.checked_order(order, pool)
        with self.assertRaises(ValueError):
            semantic.whole_pool(windows, ranked, {"a": ranked["a"]})
        for entry in semantic.packs("orchid hotel", windows, pool, ["b", "a"]).values():
            self.assertNotIn("c", entry["delivery"]["window_spans"])
