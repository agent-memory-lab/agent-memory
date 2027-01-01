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


class TestCalendarProposal(unittest.TestCase):
    def row(self, text, key="a", occurred="2026-01-03T12:00:00+00:00"):
        from experiments.public_longmemeval.public_retrieval import BlindSession
        return BlindSession(key, occurred, "user: " + text)

    def test_explicit_and_invalid_dates(self):
        from experiments.public_longmemeval import v8_temporal_normalize as n
        row = self.row("2024-02-29; June 5th, 2025; 8 Sep 2024; 2026-02-30; May 21th, 2025")
        proposals = [n.propose_day(row, s) for s in p.scan_text(row.text)]
        self.assertEqual([(v.status, v.day) for v in proposals],
                         [("proposal", "2024-02-29"), ("proposal", "2025-06-05"),
                          ("proposal", "2024-09-08"), ("invalid", None), ("invalid", None)])
        self.assertTrue(n.verify_proposal(row, proposals[0]))

    def test_relative_requires_reviewed_exact_anchor(self):
        from experiments.public_longmemeval import v8_temporal_normalize as n
        row = self.row("yesterday; 2 weeks ago; in 3 days; tomorrow")
        spans = p.scan_text(row.text)
        self.assertEqual([n.propose_day(row, s).status for s in spans], ["needs_anchor"]*4)
        values = []
        for s in spans:
            a = n.ReferenceDay(row.source_id, n.source_revision(row), s,
                               "2026-01-03", "host-review")
            q = n.propose_day(row, s, anchor=a)
            self.assertTrue(n.verify_proposal(row, q, anchor=a))
            self.assertFalse(n.verify_proposal(row, q))
            values.append(q.day)
        self.assertEqual(values, ["2026-01-02", "2025-12-20", "2026-01-06", "2026-01-04"])

    def test_no_guessed_year_or_period(self):
        from experiments.public_longmemeval import v8_temporal_normalize as n
        row = self.row("May 12; 3/4/25; last week; 3 days later; in 2 months; 7 days")
        self.assertEqual([n.propose_day(row, s).status for s in p.scan_text(row.text)],
                         ["ambiguous", "ambiguous", "unsupported", "unsupported",
                          "unsupported", "unsupported"])

    def test_source_revision_span_and_result_tampering(self):
        from dataclasses import replace
        from experiments.public_longmemeval import v8_temporal_normalize as n
        row = self.row("yesterday and tomorrow")
        first, second = p.scan_text(row.text)
        a = n.ReferenceDay(row.source_id, n.source_revision(row), first, "2026-01-03", "r")
        q = n.propose_day(row, first, anchor=a)
        for changed in (replace(row, source_id="b"), replace(row, occurred_at="2026-01-04T12:00:00+00:00"),
                        replace(row, text=row.text+" changed")):
            self.assertFalse(n.verify_proposal(changed, q, anchor=a))
        self.assertFalse(n.verify_proposal(row, replace(q, day="2026-01-01"), anchor=a))
        with self.assertRaises(ValueError):
            n.propose_day(row, second, anchor=a)
        with self.assertRaises(ValueError):
            n.propose_day(row, (first[0]+1, first[1], first[2]))

    def test_reference_overflow_is_not_a_day(self):
        from experiments.public_longmemeval import v8_temporal_normalize as n
        row = self.row("tomorrow")
        s = p.scan_text(row.text)[0]
        a = n.ReferenceDay(row.source_id, n.source_revision(row), s, "9999-12-31", "r")
        self.assertEqual(n.propose_day(row, s, anchor=a).status, "invalid")


if __name__ == "__main__":
    unittest.main()
