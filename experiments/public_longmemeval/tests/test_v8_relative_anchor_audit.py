import unittest

from experiments.public_longmemeval.v8_relative_anchor_audit import relative_hypotheses, summarize


class ConditionalAnchorTests(unittest.TestCase):
    def days(self, text, anchor="2024-03-01T00:30:00+08:00"):
        return [v[2] for v in relative_hypotheses(text, anchor)]

    def test_leap_day_and_offset(self):
        self.assertEqual(self.days("yesterday, today, tomorrow"), [
            "2024-02-29", "2024-03-01", "2024-03-02"])

    def test_compound_day(self):
        self.assertEqual(self.days("the day before yesterday and day after tomorrow"),
                         ["2024-02-28", "2024-03-03"])

    def test_exact_spans(self):
        text = "It was two weeks ago."
        [(a,b,day)] = relative_hypotheses(text, "2024-03-01T00:30:00+08:00")
        self.assertEqual((text[a:b], day), ("two weeks ago", "2024-02-16"))

    def test_do_not_collapse_ambiguous_offsets(self):
        self.assertEqual(self.days("last week; three months ago; two days after; "
                                   "twenty two days ago; 1.5 days ago; about two days ago"), [])

    def test_missing_timezone(self):
        with self.assertRaises(ValueError):
            relative_hypotheses("yesterday", "2024-03-01T00:30:00")

    def test_distinct_days_not_source_identity(self):
        inv = {
            "a": dict(relative=True, days=["2024-03-01"], absolute=[], spans=1),
            "b": dict(relative=True, days=["2024-03-01"], absolute=["2024-03-02"], spans=2),
        }
        stats = summarize(["a","b"], inv)
        self.assertEqual(stats["conditional_turns"], 2)
        self.assertEqual(stats["distinct_conditional_days"], 1)
        self.assertEqual(stats["distinct_day_pairs"], 1)
        with self.assertRaises(ValueError):
            summarize(["a","a"], inv)


if __name__ == "__main__":
    unittest.main()
