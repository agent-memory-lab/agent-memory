from dataclasses import replace
from datetime import date
import unittest

from experiments.public_longmemeval import v8_relative_time_candidates as rt


class RelativeCalendarTests(unittest.TestCase):
    def test_leap_day_and_offset(self):
        self.assertEqual(rt.normalize("yesterday", date(2024, 3, 1)),
                         (date(2024, 2, 29), date(2024, 2, 29), "day"))
        c, = rt.candidates("a", "2024-03-01T00:15:00+09:00", "user: yesterday")
        self.assertEqual(c.lower, "2024-02-29")
        self.assertEqual(c.semantic_status, "unverified")
        self.assertEqual(rt.normalize("two weeks ago", date(2024, 3, 1)),
                         (date(2024, 2, 16), date(2024, 2, 16), "day"))

    def test_intervals_not_exact_days(self):
        self.assertEqual(rt.normalize("last week", date(2024, 3, 1)),
                         (date(2024, 2, 19), date(2024, 2, 25), "interval"))
        self.assertEqual(rt.normalize("last month", date(2024, 3, 1)),
                         (date(2024, 2, 1), date(2024, 2, 29), "interval"))
        self.assertEqual(rt.normalize("next year", date(2024, 12, 31)),
                         (date(2025, 1, 1), date(2025, 12, 31), "interval"))

    def test_ambiguous_offsets_and_no_implicit_event(self):
        self.assertEqual(rt.normalize("2 months ago", date(2024, 3, 1)),
                         (None, None, "unknown"))
        self.assertEqual(rt.normalize("3 days before", date(2024, 3, 1)),
                         (None, None, "unknown"))
        self.assertEqual(rt.candidates("a", "2024-03-01T00:00:00+00:00", "user: arrived"), ())
        with self.assertRaises(ValueError):
            rt.candidates("a", "2024-03-01T00:00:00", "user: yesterday")

    def test_exact_span_and_replay_rejects_drift(self):
        stamp = "2024-03-01T00:00:00+00:00"
        text = "user: day before yesterday and tomorrow"
        first, second = rt.candidates("a", stamp, text)
        self.assertEqual(text[first.start:first.end], "day before yesterday")
        self.assertEqual(first.lower, "2024-02-28")
        self.assertEqual(second.lower, "2024-03-02")
        self.assertTrue(rt.verify(first, "a", stamp, text))
        self.assertFalse(rt.verify(first, "b", stamp, text))
        self.assertFalse(rt.verify(first, "a", stamp, text + "!"))
        self.assertFalse(rt.verify(first, "a", "2024-03-02T00:00:00+00:00", text))
        self.assertFalse(rt.verify(replace(first, semantic_status="verified"), "a", stamp, text))
