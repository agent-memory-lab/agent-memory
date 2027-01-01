"""R12-K E5 rank adapter contracts with an offline test double."""
from types import SimpleNamespace
import unittest

from experiments.public_longmemeval.v8_retrieval_e5 import E5Ranker


class Encoder:
    dimensions = 2

    def __init__(self):
        self.calls = []
        self.bad = False

    def count_tokens(self, texts):
        counts = [len(t) for t in texts]
        if len(counts) > 8 or max(counts) > 512:
            raise ValueError("outside test token window")
        return sum(counts)

    async def embed(self, texts):
        self.calls.append(tuple(texts))
        if self.bad:
            return []
        return [[1., 0.] if t.startswith("query: ") or "needle" in t
                else [0., 1.] for t in texts]


def row(key, text):
    return SimpleNamespace(source_id=key, text=text)


class TestE5Ranker(unittest.TestCase):
    def test_tail_window_and_original_identity_with_exact_meter(self):
        encoder = Encoder()
        rank = E5Ranker(encoder, max_calls=20, max_input=20000)
        rows = [row("z", "x" * 1700 + "needle"), row("a", "ordinary")]
        self.assertEqual(rank("target", rows, 2), ("z", "a"))
        self.assertEqual(rank.usage["source_rows"], 2)
        self.assertGreater(rank.usage["windows"], 2)
        self.assertEqual(rank.usage["attempted_calls"], len(encoder.calls))
        self.assertEqual(rank.usage["attempted_input"],
                         sum(map(encoder.count_tokens, encoder.calls)))
        self.assertTrue(all(len(t) <= 512 for batch in encoder.calls for t in batch))
        self.assertTrue(any("needle" in t for batch in encoder.calls for t in batch))

    def test_cumulative_allowance_preflights_before_inference(self):
        encoder = Encoder()
        rank = E5Ranker(encoder, max_calls=2, max_input=200)
        rows = [row("b", "other"), row("a", "other")]
        self.assertEqual(rank("target", rows, 2), ("a", "b"))
        with self.assertRaises(ValueError):
            rank("target", rows, 2)
        self.assertEqual(len(encoder.calls), 2)
        self.assertEqual(rank.usage["completed_cases"], 1)

    def test_bad_batch_and_duplicate_ids_fail_closed(self):
        encoder = Encoder()
        rank = E5Ranker(encoder, max_calls=20, max_input=2000)
        with self.assertRaises(ValueError):
            rank("target", [row("a", "one"), row("a", "two")], 2)
        self.assertFalse(encoder.calls)
        encoder.bad = True
        with self.assertRaises(ValueError):
            rank("target", [row("a", "one")], 2)
        self.assertEqual(rank.usage["attempted_calls"], 1)
        self.assertEqual(rank.usage["completed_cases"], 0)
