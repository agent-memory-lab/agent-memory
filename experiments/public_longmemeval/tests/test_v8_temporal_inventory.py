import unittest
from types import SimpleNamespace
from unittest.mock import patch

from experiments.public_longmemeval import v8_temporal_inventory as inv


def record(text, when="2024-02-29T12:00:00+00:00"):
    return SimpleNamespace(text=text, occurred_at=when)


class TemporalInventoryTests(unittest.TestCase):
    def test_exact_iso_and_invalid_calendar_day_separate(self):
        found = inv.surfaces("2024-02-29 2023-02-29 X2024-02-29 2024-02-29-00")
        self.assertEqual(found["iso_day"], 1)
        self.assertEqual(found["invalid_iso"], 1)

    def test_relative_partial_ambiguous_never_iso(self):
        found = inv.surfaces("I went yesterday, May 5th, 5/6/24, two weeks ago, Monday.")
        self.assertEqual(found["iso_day"], 0)
        self.assertEqual(found["month_day"], 1)
        self.assertEqual(found["numeric_date"], 1)
        self.assertEqual(found["relative"], 2)
        self.assertEqual(found["duration"], 1)
        self.assertEqual(found["weekday"], 1)

    def test_metadata_is_not_event_date(self):
        value = inv.summarize([record("I went shopping"), record("On 2024-01-01.")])
        self.assertEqual(value["records"], 2)
        self.assertEqual(value["with_surface"], 1)
        self.assertEqual(value["sources"]["iso_day"], 1)

    def test_ranked_subset_and_no_gold(self):
        q = dict(case_id="opaque", question="When did I go?", question_date="2024-03-01T00:00:00+00:00")
        pool = {"a": record("yesterday"), "b": record("2024-02-29")}
        with patch.object(inv.qa, "bm25", return_value=["a"]):
            row = inv.inventory(q, pool)
        self.assertTrue(row["lexical_question_cue"])
        self.assertEqual(row["visible"]["sources"]["iso_day"], 1)
        self.assertEqual(row["top64"]["sources"]["iso_day"], 0)
        self.assertEqual(row["top64"]["sources"]["relative"], 1)
        with self.assertRaises(ValueError):
            inv.inventory(dict(q, answer="hidden"), pool)

    def test_fail_closed_on_cohort_and_rank_drift(self):
        with self.assertRaises(ValueError):
            inv.collect({}, {}, set())
        q = dict(case_id="opaque", question="When?", question_date="2024-03-01T00:00:00+00:00")
        with patch.object(inv.qa, "bm25", return_value=["missing"]):
            with self.assertRaises(ValueError):
                inv.inventory(q, {"a": record("yesterday")})


if __name__ == "__main__":
    unittest.main()
