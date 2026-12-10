"""Offline exact-coordinate contracts; no model and no dataset download."""
import random
import unittest

from experiments.public_longmemeval.answer_turn_coverage import labelled_turn_ranges, turn_coverage
from experiments.public_longmemeval.development_retrieval import evidence_result


class AnswerTurnCoverage(unittest.TestCase):
    def setUp(self):
        self.raw = {"haystack_sessions": [[{"role": "user", "content": "echo"},
                                             {"role": "assistant", "content": "echo", "has_answer": True}],
                                            [{"role": "user", "content": "echo"}]]}
        self.labels, self.unusable = labelled_turn_ranges(self.raw)
        # Split a labelled body across two windows. First window includes an
        # identical unlabelled occurrence. Prefix bytes must never earn credit.
        self.windows = {"a": {"session_id": "session-0000", "text": "[d] user: echo\nassistant: ec", "body_start": 0, "prefix_chars": 4},
                        "b": {"session_id": "session-0000", "text": "[d] ho", "body_start": 24, "prefix_chars": 4},
                        "c": {"session_id": "session-0001", "text": "[d] user: echo", "body_start": 0, "prefix_chars": 4}}

    def row(self, *pieces):
        items = [{"source_ids": [wid], "text": self.windows[wid]["text"][lo:hi],
                  "source_chars": len(self.windows[wid]["text"]), "source_span": {"unit": "characters", "start": lo, "end": hi}}
                 for wid, lo, hi in pieces]
        return evidence_result(items, self.windows, len)

    def test_label_coordinates_and_nonlabelled_duplicate(self):
        self.assertEqual(self.labels, {"session-0000": [(22, 26)]})
        self.assertEqual(self.unusable, 0)
        report = turn_coverage(self.row(("a", 10, 14), ("c", 10, 14)), self.windows, self.labels)
        self.assertEqual(report["labelled_turn_char_fraction"], 0)

    def test_repeated_prefix_and_overlap_count_once(self):
        report = turn_coverage(self.row(("a", 26, 28), ("a", 26, 28), ("b", 0, 4)), self.windows, self.labels)
        self.assertEqual(report["labelled_turn_any_fraction"], 1)
        self.assertEqual(report["labelled_turn_char_fraction"], .5)
        self.assertEqual(report["labelled_turn_full_fraction"], 0)

    def test_join_across_windows(self):
        report = turn_coverage(self.row(("a", 26, 28), ("b", 4, 6)), self.windows, self.labels)
        self.assertEqual(report["labelled_turn_char_fraction"], 1)
        self.assertEqual(report["all_labelled_turns_full"], 1)

    def test_unknown_and_unusable_labels(self):
        self.assertIsNone(turn_coverage(self.row(), self.windows, {}))
        labels, unusable = labelled_turn_ranges({"haystack_sessions": [[{"role": "user", "content": " ", "has_answer": True}, {"role": "system", "content": "x", "has_answer": True}]]})
        self.assertEqual(labels, {})
        self.assertEqual(unusable, 2)

    def test_invalid_coordinates_or_totals_rejected(self):
        row = self.row(("a", 26, 28))
        row["delivered_window_chars"]["session-0000"] += 1
        with self.assertRaises(ValueError):
            turn_coverage(row, self.windows, self.labels)
        row = self.row(("a", 26, 28))
        row["window_spans"]["a"][0] = (26, 999)
        with self.assertRaises(ValueError):
            turn_coverage(row, self.windows, self.labels)

    def test_randomized_union_matches_character_oracle(self):
        # Independent per-character oracle for overlap and repeated prefixes.
        # Includes Unicode codepoints and partial spans across window boundaries.
        rng = random.Random(42)
        for i in range(300):
            body = "天地🌿abc" * 4
            label_lo = rng.randrange(len(body))
            label_hi = rng.randrange(label_lo + 1, len(body) + 1)
            cut = rng.randrange(1, len(body))
            windows = {"a": {"session_id": "s", "text": "[d] " + body[:cut], "body_start": 0, "prefix_chars": 4},
                       "b": {"session_id": "s", "text": "[d] " + body[cut:], "body_start": cut, "prefix_chars": 4}}
            items, oracle = [], set()
            for _ in range(rng.randrange(11)):
                wid = rng.choice(("a", "b"))
                w = windows[wid]
                lo = rng.randrange(len(w["text"]))
                hi = rng.randrange(lo + 1, len(w["text"]) + 1)
                items.append({"source_ids": [wid], "text": w["text"][lo:hi], "source_chars": len(w["text"]),
                              "source_span": {"unit": "characters", "start": lo, "end": hi}})
                oracle.update(w["body_start"] + j - 4 for j in range(max(4, lo), hi))
            row = evidence_result(items, windows, len)
            got = turn_coverage(row, windows, {"s": [(label_lo, label_hi)]})
            hit = len(oracle.intersection(range(label_lo, label_hi)))
            with self.subTest(i=i):
                self.assertEqual(got["labelled_turn_char_fraction"], hit / (label_hi - label_lo))
                self.assertEqual(got["labelled_turn_any_fraction"], float(hit > 0))
                self.assertEqual(got["all_labelled_turns_full"], float(hit == label_hi - label_lo))
