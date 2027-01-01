"""Synthetic field scanner and routing. No dataset or network dependency."""
import json
import unittest

from experiments.public_longmemeval import v8_decomposition_probe as probe


class ProbeTest(unittest.TestCase):
    def test_only_allowed_question_is_decoded(self):
        raw = json.dumps([
            {"question_id": "A", "question": "Where?", "answer": 'text "question": "x"'},
            {"question": "other", "question_id": "B"},
        ]).encode().replace(b"other", b"\\q")
        self.assertEqual(probe.project(raw, {b'"A"': "case"}, 2), ["Where?"])

    def test_duplicate_or_incomplete_is_rejected(self):
        row = {"question_id": "A", "question": "When?"}
        raw = json.dumps([row, row]).encode()
        for case in (b'"A"', b'"B"'):
            with self.assertRaises(ValueError):
                probe.project(raw, {case: "case"}, 2)

    def test_temporal_and_mixed_are_reported_separately(self):
        report = probe.summarize([
            "Where did it go and when did it arrive?",
            "How many calendar days from packing to delivery?",
            "Who packed it, and how many days between packing and delivery?",
        ], 1024)
        counts = report["reviewed"]["counts"]
        self.assertEqual(sum(counts.values()), 3)
        self.assertEqual(counts["explicit_multi"], 1)
        self.assertTrue(all(counts[name] == 1 for name in probe.HOST))
