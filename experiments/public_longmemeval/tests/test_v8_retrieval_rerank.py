"""R12-O cross-encoder contracts, no model weights or evaluator labels."""
import unittest
from types import SimpleNamespace

from experiments.public_longmemeval import v8_retrieval_qa as retrieval
from experiments.public_longmemeval.v8_retrieval_rerank import CrossEncoderRanker


class Encoder:
    def __init__(self):
        self.batches = []
        self.bad = False

    def encode(self, question, text):
        return tuple(map(ord, question + "|" + text))

    def score(self, rows):
        self.batches.append(rows)
        if self.bad:
            return [float("nan")] * len(rows)
        return [float(ord("!") in r) for r in rows]


def row(key, text):
    return SimpleNamespace(source_id=key, text=text)


class TestCrossEncoder(unittest.TestCase):
    def test_long_tail_and_stable_ties(self):
        encoder = Encoder()
        rank = CrossEncoderRanker(encoder, max_calls=20, max_input=20000)
        result = rank("target", [row("z", "ordinary"), row("a", "ordinary"),
                                 row("tail", "x" * 1700 + "!")])
        self.assertEqual(result, ("tail", "z", "a"))
        self.assertEqual(rank.usage["source_rows"], 3)
        self.assertGreater(rank.usage["windows"], 3)
        self.assertEqual(rank.usage["calls"], len(encoder.batches))
        self.assertEqual(rank.usage["input"],
                         sum(len(r) for b in encoder.batches for r in b))
        self.assertEqual(rank.usage["padded_input"],
                         sum(len(b) * max(map(len, b)) for b in encoder.batches))
        self.assertTrue(all(1 <= len(r) <= 512 for b in encoder.batches for r in b))

    def test_reserve_whole_case_before_inference(self):
        encoder = Encoder()
        rank = CrossEncoderRanker(encoder, max_calls=1, max_input=100)
        with self.assertRaises(ValueError):
            rank("target", [row("a", "x" * 1700)])
        self.assertFalse(encoder.batches)
        self.assertEqual(rank.usage["attempted_calls"], 0)
        self.assertEqual(rank("q", [row("a", "x")]), ("a",))
        with self.assertRaises(ValueError):
            rank("q", [row("b", "y")])
        self.assertEqual(len(encoder.batches), 1)

    def test_duplicate_bad_score_and_impossible_pair(self):
        encoder = Encoder()
        rank = CrossEncoderRanker(encoder, max_calls=20, max_input=20000)
        with self.assertRaises(ValueError):
            rank("q", [row("a", "x"), row("a", "y")])
        with self.assertRaises(ValueError):
            rank("q" * 512, [row("a", "x")])
        self.assertFalse(encoder.batches)
        encoder.bad = True
        with self.assertRaises(ValueError):
            rank("q", [row("a", "x")])
        self.assertEqual(rank.usage["attempted_calls"], 1)
        self.assertEqual(rank.usage["completed_cases"], 0)

    def test_existing_same_pool_kernel_and_visible_scope(self):
        q = dict(case_id="test", question="target", question_date="2026-03-01T00:00:00+00:00")
        record = dict(case_id="test", sessions=[
            dict(source_id="a", occurred_at="2026-01-01T00:00:00+00:00",
                 turns=[dict(role="user", content="target ordinary")]),
            dict(source_id="b", occurred_at="2026-02-01T00:00:00+00:00",
                 turns=[dict(role="user", content="important!")]),
            dict(source_id="c", occurred_at="2026-04-01T00:00:00+00:00",
                 turns=[dict(role="user", content="future!")]),
        ])
        encoder = Encoder()
        rank = CrossEncoderRanker(encoder, max_calls=20, max_input=20000)

        def semantic(question, visible, depth):
            self.assertEqual({r.source_id for r in visible}, {"a.t0000", "b.t0000"})
            return ["a.t0000", "b.t0000"]

        plans, requests = retrieval.plan_case(q, record, lambda p: len(p) // 3 + 1,
                                             semantic, rerank=rank, limit=512)
        self.assertEqual(plans["rrf"]["ranked"], ["a.t0000", "b.t0000"])
        self.assertEqual(plans["reranked"]["ranked"], ["b.t0000", "a.t0000"])
        self.assertEqual(rank.usage["source_rows"], 2)
        self.assertTrue(all("future!" not in p for p, _ in requests.values()))
        self.assertTrue(all(a["prompt_tokens"] <= 512 for a in plans.values()))
