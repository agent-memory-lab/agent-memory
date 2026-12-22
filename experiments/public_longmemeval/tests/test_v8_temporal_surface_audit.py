from unittest import TestCase
from datetime import datetime

from experiments.public_longmemeval.v8_temporal_surface_audit import surfaces, turn_inventory, counts_for, propose_relative_day, proposal_profile, ANCHOR_PROVENANCE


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

    def test_exact_relative_proposal_calendar_boundaries(self):
        anchor = datetime.fromisoformat("2024-03-01T00:30:00+08:00")
        self.assertEqual(propose_relative_day("yesterday",anchor),"2024-02-29")
        self.assertEqual(propose_relative_day("today",anchor),"2024-03-01")
        self.assertEqual(propose_relative_day("two days ago",anchor),"2024-02-28")
        self.assertEqual(propose_relative_day("tomorrow",anchor),"2024-03-02")

    def test_ambiguous_or_unbound_relative_expressions_refuse(self):
        anchor = datetime.fromisoformat("2026-01-03T00:00:00+00:00")
        for phrase in ("last Monday","next week","two days after","3 days later","9999 days ago","a month ago","this year"):
            with self.subTest(phrase=phrase):
                self.assertIsNone(propose_relative_day(phrase,anchor))
        with self.assertRaisesRegex(ValueError,"timezone"):
            propose_relative_day("today",datetime(2026,1,3))

    def test_relative_hypothesis_binds_source_anchor_not_question_date(self):
        record = {"case_id":"synthetic","sessions":[{"source_id":"session-0000",
            "occurred_at":"2026-01-01T00:30:00+08:00",
            "turns":[{"role":"user","content":"Yesterday was busy; last week was quiet."}]}]}
        _, a = turn_inventory(record,"2026-01-03T00:00:00+00:00")
        _, b = turn_inventory(record,"2026-02-03T00:00:00+00:00")
        self.assertEqual(a,b)
        c = counts_for(a,a)
        self.assertEqual((c["relative"],c["relative_exact_proposal"],c["relative_unresolved"]),(2,1,1))
        record["sessions"][0]["occurred_at"] = "2026-01-02T00:30:00+08:00"
        _, changed = turn_inventory(record,"2026-02-03T00:00:00+00:00")
        self.assertNotEqual(a,changed)

    def test_distinct_days_not_expression_count_and_role_not_authority(self):
        record = {"case_id":"synthetic","sessions":[{"source_id":"session-0000",
            "occurred_at":"2026-01-03T00:00:00+00:00",
            "turns":[{"role":"user","content":"Yesterday was busy; yesterday was long."},
                     {"role":"assistant","content":"Yesterday, and two days ago."}]}]}
        _, inventory = turn_inventory(record,"2026-01-04T00:00:00+00:00")
        self.assertEqual(counts_for(inventory,inventory)["relative_exact_proposal"],4)
        self.assertEqual(proposal_profile(inventory,inventory), {
            "source_turns":2,"user_turns":1,"assistant_turns":1,
            "distinct_days":2,"distinct_user_days":1,"trusted_anchor_turns":0})
        self.assertTrue(all(r["anchor_provenance"] == ANCHOR_PROVENANCE for r in inventory.values()))

    def test_duplicate_day_across_turns_is_not_a_distinct_day(self):
        record = {"case_id":"synthetic","sessions":[{"source_id":"session-0000",
            "occurred_at":"2026-01-03T00:00:00+00:00",
            "turns":[{"role":"user","content":"Yesterday."},
                     {"role":"user","content":"Yesterday again."}]}]}
        _, inventory = turn_inventory(record,"2026-01-04T00:00:00+00:00")
        profile = proposal_profile(inventory,inventory)
        self.assertEqual((profile["source_turns"],profile["distinct_days"]),(2,1))
        inventory["session-0000.t0000"]["anchor_provenance"] = "trusted"
        with self.assertRaisesRegex(ValueError,"provenance"):
            proposal_profile(inventory,inventory)

    def test_empty_profile_does_not_assert_trust(self):
        self.assertEqual(proposal_profile((),{}), {
            "source_turns":0,"user_turns":0,"assistant_turns":0,
            "distinct_days":0,"distinct_user_days":0,"trusted_anchor_turns":0})
