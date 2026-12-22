import unittest

from experiments.public_longmemeval.v8_temporal_operand_inventory import features, pool_summary


class TemporalInventoryTests(unittest.TestCase):
    def test_calendar_validity(self):
        self.assertEqual(features("2024-02-29; 2023-02-29; 2024-13-01")["absolute"],
                         ["2024-02-29"])

    def test_named_dates_deduplicate(self):
        self.assertEqual(features("May 3, 2024; 3 May 2024; 2024-05-03")["absolute"],
                         ["2024-05-03"])

    def test_no_year_inference(self):
        r = features("May 3; yesterday; two days ago")
        self.assertEqual(r["absolute"], [])
        self.assertEqual(r["partial_month_day"], 1)
        self.assertEqual(r["relative_mentions"], 2)

    def test_not_substring_of_identifier(self):
        self.assertEqual(features("abc2024-01-02; 2024-01-02-extra")["absolute"], [])

    def test_full_month_day_not_partial(self):
        self.assertEqual(features("September 12, 2024")["partial_month_day"], 0)

    def test_counts_not_number_of_mentions(self):
        by_key = {"a": features("May 3, 2024; May 3, 2024"),
                  "b": features("2024-05-03; June 4, 2024; last week")}
        self.assertEqual(pool_summary(["a", "b"], by_key),
                         dict(turns=2, absolute_turns=2, distinct_absolute_dates=2,
                              relative_turns=1, partial_turns=0))
        for keys in (["a", "a"], ["missing"]):
            with self.assertRaises(ValueError):
                pool_summary(keys, by_key)
