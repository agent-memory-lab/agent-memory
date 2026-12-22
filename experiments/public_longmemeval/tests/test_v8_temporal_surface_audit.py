from unittest import TestCase

from experiments.public_longmemeval.v8_temporal_surface_audit import surfaces, turn_inventory, counts_for


class TemporalSurfaceAuditTests(TestCase):
    def test_exact_and_invalid_calendar_days(self):
        text = "2024-02-29 and 2025-02-29; February 29, 2024; 29 February 2025"
        hits = surfaces(text)
        self.assertEqual([(k,text[a:b],d) for k,a,b,d in hits], [
            ("iso","2024-02-29","2024-02-29"),
            ("invalid_calendar","2025-02-29",None),
            ("absolute_text","February 29, 2024","2024-02-29"),
            ("invalid_calendar","29 February 2025",None),
        ])

    def test_relative_partial_and_ambiguous_never_normalize(self):
        text = "Last Monday, March 2, yesterday and 3 days ago; 4/5/26."
        hits = surfaces(text)
        self.assertEqual([x[0] for x in hits],["relative","partial","relative","relative","ambiguous_numeric"])
        self.assertTrue(all(x[3] is None for x in hits))

    def test_no_overlapping_shorter_match(self):
        text = "Mar 2, 2026; next Wednesday; Wednesday"
        hits = surfaces(text)
        self.assertEqual([x[0] for x in hits],["absolute_text","relative","weekday"])
        self.assertTrue(all(left[2] <= right[1] for left,right in zip(hits,hits[1:])))

    def test_future_sessions_excluded_and_session_date_not_event(self):
        record = {"case_id":"synthetic","sessions":[
            {"source_id":"session-0000","occurred_at":"2026-01-02T00:00:00+00:00","turns":[{"role":"user","content":"No date here."}]},
            {"source_id":"session-0001","occurred_at":"2026-01-04T00:00:00+00:00","turns":[{"role":"user","content":"It happened 2026-01-04."}]},
        ]}
        visible, inventory = turn_inventory(record,"2026-01-03T00:00:00+00:00")
        self.assertEqual(len(visible["sessions"]),1)
        self.assertEqual(set(inventory),{"session-0000.t0000"})
        self.assertEqual(sum(counts_for(inventory,inventory).values()),0)

    def test_binding_digest_changes_with_content_even_if_date_same(self):
        s = {"source_id":"session-0000","occurred_at":"2026-01-02T00:00:00+00:00","turns":[{"role":"user","content":"Plan: 2026-01-02"}]}
        record = {"case_id":"synthetic","sessions":[s]}
        _, a = turn_inventory(record,"2026-01-03T00:00:00+00:00")
        s["turns"][0]["content"] = "Done: 2026-01-02"
        _, b = turn_inventory(record,"2026-01-03T00:00:00+00:00")
        key = "session-0000.t0000"
        self.assertEqual(a[key]["counts"],b[key]["counts"])
        self.assertNotEqual(a[key]["digest"],b[key]["digest"])

    def test_missing_timezone_and_label_metadata_rejected(self):
        record = {"case_id":"synthetic","sessions":[]}
        with self.assertRaisesRegex(ValueError,"timezone"):
            turn_inventory(record,"2026-01-03")
        with self.assertRaises(ValueError):
            turn_inventory({**record,"answer":"hidden"},"2026-01-03T00:00:00+00:00")
