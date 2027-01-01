import unittest

from experiments.public_longmemeval.v8_budget_windows import windows


class OriginalWindowTests(unittest.TestCase):
    def spans(self, question, text):
        offsets = windows(question, text)
        self.assertEqual(offsets, windows(question, text))
        self.assertLessEqual(len(offsets), 7)
        self.assertEqual(len(offsets), len(set(offsets)))
        self.assertTrue(all(0 <= a < b <= len(text) for a, b in offsets))
        return [text[a:b] for a, b in offsets]

    def test_correction_and_following_restriction_never_separated(self):
        corrected = "Lisbon was on April 3. Actually, it was May 1. Only for members."
        text = "The train was late. " + corrected + " It rained."
        spans = self.spans("When did I visit Lisbon?", text)
        self.assertEqual(spans[0], corrected)
        self.assertIn(text, spans)
        for s in spans:
            if any(k in s for k in ("Lisbon", "May", "members")):
                self.assertIn(corrected, s)

    def test_unicode_positions_and_unchanged_punctuation(self):
        pair = "机票原价是800元。\r\n更正，是750元。"
        text = "🌄 前言。" + pair + "还有住宿。"
        spans = self.spans("机票多少钱？", text)
        self.assertEqual(spans[0], pair)
        self.assertTrue(all(("800" in s) == ("750" in s) for s in spans))

    def test_number_and_negation_remain_intact(self):
        wanted = "Dr. Vega never paid $2,150.90 for a ticket."
        spans = self.spans("What did Vega pay for the ticket?", "Details. " + wanted + " End.")
        self.assertEqual(spans[0], wanted)

    def test_long_list_locality(self):
        text = ", ".join([f"item {i}" for i in range(150)] + ["marker costs $1,234.50"]
                         + ["more"] * 40)
        spans = self.spans("How much does the marker cost?", text)
        self.assertIn("marker costs $1,234.50", spans[0])
        self.assertLess(len(spans[0]), 60)
        self.assertTrue(all(len(s) <= 900 for s in spans))

    def test_short_answer_with_no_shared_terms(self):
        self.assertEqual(self.spans("Destination?", "  Kyoto.  ")[-1], "  Kyoto.  ")

    def test_empty_and_unsplittable(self):
        for raw in ("", "   !!!", "🌄---\n...", "x" * 2000):
            self.assertEqual(self.spans("When?", raw), [])

    def test_late_hit_survives_and_whole_turn_is_available(self):
        text = "Background. " * 40 + "Delivery arrived after 10. It was fine."
        spans = self.spans("When did delivery arrive?", text)
        self.assertEqual(spans[0], "Delivery arrived after 10.")
        self.assertIn(text, spans)

    def test_reviewed_late_interval_survives_lexical_cutoff(self):
        text = "Atlas opens on Monday. " * 60 + "It was Friday. Actually, Saturday. Only for members."
        a = text.index("Saturday")
        required = ((a, a + len("Saturday")),)
        self.assertFalse(any(l <= a and required[0][1] <= r for l, r in windows("Atlas opens?", text)))
        got = windows("Atlas opens?", text, required=required)
        self.assertLessEqual(len(got), 7)
        self.assertEqual(text[got[0][0]:got[0][1]],
                         "It was Friday. Actually, Saturday. Only for members.")

    def test_reviewed_envelope_covers_more_than_three_units(self):
        text = "Atlas opens. " * 80 + "Alpha. Beta. Gamma. Delta. Epsilon."
        a, b = text.index("Alpha"), text.index("Epsilon") + len("Epsilon")
        required = ((a, a + 5), (b - 7, b))
        got = windows("Atlas opens?", text, required=required)
        self.assertEqual(text[got[0][0]:got[0][1]], "Alpha. Beta. Gamma. Delta. Epsilon.")
        self.assertTrue(all(0 <= l < r <= len(text) and r - l <= 900 for l, r in got))
