"""No benchmark data, network, or model is required for these contracts."""
import json
import unittest
from unittest.mock import patch

from experiments.public_longmemeval import v8_temporal_operand_probe as probe


class TestTemporalOperandProbe(unittest.TestCase):
    def test_pairs_share_question_and_evidence_and_hide_label(self):
        rows = probe.cases()
        self.assertEqual(len(rows), 24)
        for left, right in zip(rows[::2], rows[1::2], strict=True):
            self.assertEqual(left[0], right[0])
            self.assertEqual(left[1]["question"], right[1]["question"])
            self.assertEqual(left[1]["evidence"], right[1]["evidence"])
            self.assertNotEqual(left[1]["answer"], right[1]["answer"])
            self.assertNotEqual(left[2], right[2])
            for _, row, _ in (left, right):
                _, raw = probe.payload(row, probe.AXIS)
                self.assertEqual(set(json.loads(raw)), {"question", "evidence", "answer"})

    def test_invalid_cohort_fails_before_classifier_call(self):
        called = []
        with patch.object(probe, "CONTROLS", probe.CONTROLS[:-1]):
            with self.assertRaises(ValueError):
                probe.evaluate(lambda *a: called.append(a))
        self.assertEqual(called, [])

    def test_receipt_requires_complete_calls_and_no_false_accept(self):
        cases = probe.cases()
        expected = iter(r[2] for r in cases)
        usage = dict(calls=24, input=2400, output=240)
        rows, summary = probe.report(lambda *_: (next(expected), "valid"), usage)
        self.assertTrue(summary["capability_gate"])
        self.assertFalse(summary["formal_gate"])
        self.assertIsNone(summary["qa_accuracy"])
        self.assertEqual(summary["counts"]["positive"], 12)
        self.assertEqual(summary["counts"]["negative"], 12)
        self.assertTrue(all(set(r) == {"family", "expected", "verdict", "correct"} for r in rows))
        _, bad = probe.report(lambda *_: (True, "valid"), usage)
        self.assertFalse(bad["capability_gate"])
        self.assertEqual(bad["counts"]["false_accept"], 12)
        with self.assertRaises(ValueError):
            probe.report(lambda *_: (True, "valid"), dict(calls=25, input=2500, output=250))

    def test_unresolved_not_retried_or_treated_as_correct(self):
        n = []
        def blocked(*_):
            n.append(1)
            raise ValueError("calibration allowance exceeded")
        _, summary = probe.report(blocked, dict(calls=0, input=0, output=0))
        self.assertEqual(len(n), 24)
        self.assertEqual(summary["counts"]["unresolved"], 24)
        self.assertFalse(summary["capability_gate"])

    def test_request_rejects_expected_label_and_scalar_evidence(self):
        _, row, _ = probe.cases()[0]
        for bad in (dict(row, expected=True), dict(row, evidence="text"),
                    dict(row, answer="<|end|>")):
            with self.assertRaises(ValueError):
                probe.payload(bad, probe.AXIS)
