"""Authored protocol probe contract, no actual inference."""
from collections import Counter
import unittest

from experiments.public_longmemeval import v8_reader_span_probe as probe
from experiments.public_longmemeval import v8_reader_notes as notes


class TestSpanProbe(unittest.TestCase):
    def test_matched_caps_and_no_raw_results(self):
        physical, receipts = Counter(), []
        count = lambda p: len(p) // 3 + 1
        def predict(p):
            raw = "1" if notes.SPAN_NOTE in p else '[[1,"not found"]]'
            n, out = count(p), 2
            physical.update(calls=1, input=n, output=out)
            receipts.append(dict(call_index=physical["calls"], input=n, output=out,
                                 finish_reason="stop", adapter_discarded=False))
            return raw, n, out
        result = probe.run(count, predict, physical, receipts)
        self.assertEqual(result["usage"]["calls"], 12)
        self.assertEqual(result["arms"]["span_ids"]["bound"], 6)
        self.assertEqual(result["arms"]["quote"]["bound"], 0)
        self.assertNotIn("not found", repr(result))
        self.assertIsNone(result["qa_accuracy"])

    def test_pair_preflight_zero_calls(self):
        result = probe.run(lambda _: 1025, lambda _: self.fail("unexpected call"),
                           Counter(), [])
        self.assertEqual(result["usage"]["calls"], 0)
        self.assertEqual(result["feasible"], 0)
