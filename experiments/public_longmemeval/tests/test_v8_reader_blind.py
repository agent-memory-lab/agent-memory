"""R12-G blind collection/seal regression with a non-model test adapter."""
from collections import Counter
from copy import deepcopy
import contextlib
import io
import unittest
from unittest.mock import patch

from experiments.public_longmemeval import v8_reader_blind as driver
from experiments.public_longmemeval import v8_reader_diagnostic as probe
from experiments.public_longmemeval import v8_active_qa as qa
from experiments.public_longmemeval.public_retrieval import BlindSession


class TestReaderBlind(unittest.TestCase):
    def setUp(self):
        self.queries = {str(i): dict(case_id=str(i), question="When?",
                        question_date="2026-03-01T00:00:00+00:00") for i in range(50)}
        self.corpus = {k: {} for k in self.queries}
        self.pool = {"a": BlindSession("a", "2026-02-01T00:00:00+00:00", "user: Friday")}
        self.physical = Counter()
        self.prompts = []

    def predict(self, prompt):
        self.prompts.append(prompt)
        self.physical.update(calls=1, input=len(prompt), output=4)
        return "1: Friday", len(prompt), 4

    def collect(self, predict=None, pack=("a",), count=len):
        with patch.object(qa, "projection", return_value=self.pool), \
             patch.object(qa, "pack", return_value=pack), \
             patch.object(qa, "bm25", return_value=["a"]), \
             contextlib.redirect_stdout(io.StringIO()):
            return driver.collect(self.queries, self.corpus, count,
                                  predict or self.predict, self.physical)

    def test_full_collection_and_alternating_order(self):
        seal, visible = self.collect()
        self.assertEqual(seal["usage"]["calls"], 100)
        self.assertEqual(len(seal["rows"]), 50)
        self.assertNotIn(probe.GUIDED, self.prompts[0])
        self.assertIn(probe.GUIDED, self.prompts[1])
        self.assertIn(probe.GUIDED, self.prompts[2])
        self.assertNotIn(probe.GUIDED, self.prompts[3])
        self.assertEqual(seal["rows"][0]["delivery_status"], "partial")
        for field in ("usage", "packet", "delivery"):
            bad = deepcopy(seal)
            if field == "usage":
                bad["usage"]["calls"] -= 1
            elif field == "packet":
                bad["rows"][0]["packet"] = ["other"]
            else:
                bad["rows"][0]["delivery_status"] = "hypothesis"
            with self.assertRaises(ValueError):
                driver.validate_seal(bad, set(self.queries), visible)

    def test_empty_and_over_budget_are_not_refusals(self):
        for pack, count, expected in (((), len, "no_evidence"),
                                      (("a",), lambda _: qa.INPUT + 1, "over_budget")):
            seal, _ = self.collect(pack=pack, count=count)
            self.assertEqual(seal["usage"]["calls"], 0)
            self.assertTrue(all(r["status"] == expected and not r["arms"]
                                for r in seal["rows"]))
        self.assertEqual(self.prompts, [])

    def test_bad_physical_receipt_stops_at_first_call(self):
        def bad(prompt):
            self.prompts.append(prompt)
            return "1: Friday", len(prompt), 4
        with self.assertRaises(ValueError):
            self.collect(predict=bad)
        self.assertEqual(len(self.prompts), 1)
