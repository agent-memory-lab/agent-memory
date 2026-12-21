"""No model dependency: candidate cap, source accounting and frozen scoring."""
import unittest
from collections import Counter, deque
from types import SimpleNamespace
from experiments.public_longmemeval.v8_native_e5_depth import (
    candidate_arms, batches, coverage, validate_row, sources, MAX_CHARS, DEPTHS,
    account_receipt, validate_meter,
)


class NativeE5DepthTests(unittest.TestCase):
    def setUp(self):
        self.record = {"sessions": [{"source_id": "session-0000",
            "occurred_at": "2026-01-01T00:00:00+00:00",
            "turns": [{"role": "user", "content": "red bike"},
                      {"role": "assistant", "content": "blue car"},
                      {"role": "user", "content": "x" * MAX_CHARS},
                      {"role": "user", "content": "a third fact"}]}]}
        self.keys = list(sources(self.record))
        self.ranking = [[k, len(t)] for k, (t, _) in sources(self.record).items()]
        self.expected = {"case_id": "case-demo", "ranking": self.ranking}
        self.row = {**self.expected, "indexed": self.keys[:2],
                    "token_rejected": self.keys[3:], "length_rejected": 1,
                    "dense": self.keys[:2][::-1]}
        self.row["arms"] = {str(d): candidate_arms(self.ranking, self.row["dense"], d)
                            for d in DEPTHS}

    def test_strict_length_and_fusion_preserve_lexical_fallback(self):
        arms = self.row["arms"]["8"]
        self.assertNotIn(self.keys[2], arms["bm25"])
        self.assertIn(self.keys[3], arms["bm25"])
        self.assertNotIn(self.keys[3], arms["dense"])
        self.assertIn(self.keys[3], arms["fusion"])
        self.assertEqual(len(set(arms["fusion"])), len(arms["fusion"]))
        validate_row(self.row, self.expected, self.record)

    def test_reject_accounting_or_rank_tamper(self):
        with self.assertRaises(ValueError):
            validate_row({**self.row, "token_rejected": []}, self.expected, self.record)
        with self.assertRaises(ValueError):
            validate_row({**self.row, "dense": [self.keys[3]]}, self.expected, self.record)
        with self.assertRaises(ValueError):
            validate_row({**self.row, "arms": {}}, self.expected, self.record)

    def test_batch_cap_counts_windows_not_events(self):
        values = [("a", "a", 5), ("b", "b", 4), ("c", "c", 4)]
        self.assertEqual(list(batches(values)), [{"a": "a"}, {"b": "b", "c": "c"}])
        with self.assertRaises(ValueError):
            list(batches([("a", "a", 9)]))

    def test_reject_legacy_tail_meter_and_bad_totals(self):
        expected = {"windows": 900, "calls": 200}
        actual = {**expected, "input_tokens": 40000, "metering": "per-dispatch-receipt/1"}
        validate_meter(actual, expected)
        for changes in ({"calls": 128}, {"metering": None}, {"input_tokens": 0},
                        {"windows": 899}, {"calls": True}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_meter({**actual, **changes}, expected)

    def test_receipt_meter_survives_ring_eviction(self):
        history = deque(maxlen=128)
        runtime = SimpleNamespace(receipts=history)
        usage = Counter()
        for i in range(1, 201):
            history.append(SimpleNamespace(task="embedding", outcome="completed", counted_input=i))
            account_receipt(runtime, usage)
        self.assertEqual(len(history), 128)
        self.assertEqual(usage, {"calls": 200, "input_tokens": 20100})
        history.append(SimpleNamespace(task="embedding", outcome="rejected", counted_input=None))
        with self.assertRaises(ValueError):
            account_receipt(runtime, usage)

    def test_coverage_never_counts_unanswerable_complete(self):
        v = coverage(self.row, {self.keys[3]})["8"]
        self.assertEqual(v["bm25"]["complete"], 1)
        self.assertEqual(v["dense"]["complete"], 0)
        self.assertEqual(v["fusion"]["complete"], 1)
        self.assertEqual(coverage(self.row, set())["8"]["fusion"]["complete"], 0)


if __name__ == "__main__":
    unittest.main()
