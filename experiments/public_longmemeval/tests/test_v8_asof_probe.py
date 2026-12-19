import unittest

from experiments.public_longmemeval.v8_asof_probe import visible, stress


class VisibilityTests(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="c", question_date="2026-03-01T00:00:00+08:00", question="city")
        self.before = "2026-02-28T15:59:59Z"
        self.now = "2026-02-28T16:00:00Z"
        self.after = "2026-02-28T16:00:01Z"
        self.row = dict(source_id="a", occurred_at=self.now, turns=[])
        self.corpus = dict(case_id="c", sessions=[self.row])

    def test_equal_boundary_across_offsets(self):
        self.assertEqual(visible(self.q, self.corpus, {"a": self.now}), self.corpus)

    def test_future_event_even_if_known(self):
        self.row["occurred_at"] = self.after
        self.assertEqual(visible(self.q, self.corpus, {"a": self.before})["sessions"], [])

    def test_late_arrival(self):
        self.row["occurred_at"] = self.before
        self.assertEqual(visible(self.q, self.corpus, {"a": self.after})["sessions"], [])

    def test_injection_does_not_change_input(self):
        c, r = stress(self.q, self.corpus, {"a": self.now})
        self.assertEqual(visible(self.q, c, r), self.corpus)
        self.assertEqual(len(c["sessions"]), 3)

    def test_no_default_visibility(self):
        for rec in [{}, {"a": "2026-02-28T11:00"}, {"b": self.now}]:
            with self.assertRaises(ValueError):
                visible(self.q, self.corpus, rec)
        with self.assertRaises(ValueError):
            visible(dict(self.q, case_id="other"), self.corpus, {"a": self.now})
        self.corpus["sessions"].append(self.row)
        with self.assertRaises(ValueError):
            visible(self.q, self.corpus, {"a": self.now})
