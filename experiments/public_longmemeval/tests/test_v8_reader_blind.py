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

    def collect(self, predict=None, pack=("a",), count=len, *, receipts=None):
        with patch.object(qa, "projection", return_value=self.pool), \
             patch.object(qa, "pack", return_value=pack), \
             patch.object(qa, "bm25", return_value=["a"]), \
             contextlib.redirect_stdout(io.StringIO()):
            return driver.collect(self.queries, self.corpus, count,
                                  predict or self.predict, self.physical, receipts=receipts)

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

    def test_independent_receipts_bind_alternating_order_and_discard(self):
        receipts = []

        def observed(prompt):
            self.prompts.append(prompt)
            self.physical.update(calls=1, input=len(prompt), output=4)
            finish = "length" if self.physical["calls"] == 2 else "stop"
            return qa._completion_receipt(
                {"finish_reason": finish, "text": "1: Friday"}, len(prompt), 4,
                self.physical["calls"], receipts.append,
                prompt_sha256=probe.digest(prompt))

        seal, visible = self.collect(predict=observed, receipts=receipts)
        self.assertEqual(seal["schema"], driver.RECEIPT_PINS["schema"])
        self.assertEqual(seal["rows"][0]["arms"]["guided"]["status"], "invalid")
        self.assertEqual(seal["rows"][1]["arms"]["guided"]["physical_receipt"]["call_index"], 3)
        for mutation in ("digest", "missing", "downgrade", "order", "discard"):
            bad = deepcopy(seal)
            arm = bad["rows"][0]["arms"]["guided"]
            if mutation == "digest":
                arm["physical_receipt"]["adapter_prompt_sha256"] = "0" * 64
            elif mutation == "missing":
                del arm["physical_receipt"]
            elif mutation == "downgrade":
                bad["schema"] = driver.PINS["schema"]
            elif mutation == "order":
                bad["rows"][0], bad["rows"][1] = bad["rows"][1], bad["rows"][0]
            else:
                arm["physical_receipt"]["adapter_discarded"] = False
            with self.assertRaises(ValueError):
                driver.validate_seal(bad, set(self.queries), visible)

    def test_wrong_input_receipt_stops_before_second_call(self):
        receipts = []

        def wrong(prompt):
            raw, inp, out = self.predict(prompt)
            return qa._completion_receipt(
                {"finish_reason": "stop", "text": raw}, inp, out,
                self.physical["calls"], receipts.append,
                prompt_sha256="0" * 64)

        with self.assertRaises(ValueError):
            self.collect(predict=wrong, receipts=receipts)
        self.assertEqual(len(self.prompts), 1)
