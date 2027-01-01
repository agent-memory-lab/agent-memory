"""Contracts for blind temporal-expression inventory, not QA results."""
from types import SimpleNamespace
import unittest

from experiments.public_longmemeval import v8_temporal_operand_preflight as p


class TestTemporalOperandPreflight(unittest.TestCase):
    def test_exact_coordinates_and_invalid_day(self):
        text = "user: 2026-02-30, 2024-02-29 and 2024-02-29; 12024-02-29"
        spans = p.scan_text(text)
        self.assertEqual([(text[a:b], k) for a,b,k in spans],
                         [("2026-02-30", "invalid_iso"), ("2024-02-29", "iso"),
                          ("2024-02-29", "iso")])
        inv = p.inventory({"a": SimpleNamespace(text=text)}, ["a"])
        self.assertEqual(inv["distinct_iso_days"], 1)
        self.assertEqual(inv["counts"]["iso"], 2)

    def test_non_iso_patterns_are_not_witnesses(self):
        text = "June 5, 2025; 8 Sep 2024; May 12; 3/4/25; two days; 3 weeks ago; 7 days"
        inv = p.inventory({"a": SimpleNamespace(text=text)}, ["a"])
        self.assertEqual(inv["distinct_iso_days"], 0)
        self.assertEqual(inv["counts"]["named_full"], 2)
        self.assertEqual(inv["counts"]["named_partial"], 1)
        self.assertEqual(inv["counts"]["numeric"], 1)
        self.assertEqual(inv["counts"]["relative"], 1)
        self.assertEqual(inv["counts"]["duration"], 1)

    def test_metadata_is_not_event_evidence(self):
        row = SimpleNamespace(text="user: I went hiking.", occurred_at="2026-10-03")
        self.assertEqual(sum(p.inventory({"a": row}, ["a"])["counts"].values()), 0)

    def test_pool_and_packet_boundary(self):
        pool = {k: SimpleNamespace(text=v) for k,v in
                {"a":"2026-01-01", "b":"2026-01-02", "c":"2026-01-03"}.items()}
        summary = p.aggregate([dict(ranked=p.inventory(pool, ["a", "b"]),
                                    packed=p.inventory(pool, ["a"]))])
        self.assertEqual(summary["two_iso_lost_in_packet"], 1)
        self.assertEqual(summary["ranked"]["mentions"]["iso"], 2)
        with self.assertRaises(ValueError):
            p.inventory(pool, ["a", "a"])
        with self.assertRaises(ValueError):
            p.inventory(pool, ["absent"])

    def test_long_record_is_reported_not_truncated(self):
        inv = p.inventory({"a": SimpleNamespace(text="x"*p.MAX_CHARS+" 2026-01-01")}, ["a"])
        self.assertEqual(inv["skipped_long_records"], 1)
        self.assertEqual(inv["counts"]["iso"], 0)


if __name__ == "__main__":
    unittest.main()
