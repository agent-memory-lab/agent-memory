from unittest import TestCase
from experiments.public_longmemeval.v8_reference_cutoff_audit import classify,evaluate,summarize


class ReferenceCutoffTests(TestCase):
    def record(self):
        return {"case_id":"synthetic","sessions":[
            {"source_id":"a","occurred_at":"2026-03-10T08:00:00+00:00","turns":[{"role":"user","content":"A"}]},
            {"source_id":"b","occurred_at":"2026-03-10T12:00:00+00:00","turns":[{"role":"user","content":"B"}]},
            {"source_id":"c","occurred_at":"2026-03-11T00:00:00+00:00","turns":[{"role":"user","content":"C"}]}]}

    def test_strict_same_day_and_all_history_distinct(self):
        arms,relations=classify(self.record(),"2026-03-10T08:00:00+00:00")
        self.assertEqual(relations,{"a.t0000":"strict","b.t0000":"later_same_day","c.t0000":"later_day"})
        self.assertEqual([len(arms[k]["sessions"]) for k in ("strict_timestamp","same_calendar_day","all_history")],[1,2,3])

    def test_offset_unknown_or_mixed_rejected(self):
        with self.assertRaises(ValueError):
            classify(self.record(),"2026-03-10T08:00:00")
        with self.assertRaises(ValueError):
            classify(self.record(),"2026-03-10T08:00:00+08:00")

    def test_visibility_not_rank_hit(self):
        _,relations=classify(self.record(),"2026-03-10T08:00:00+00:00")
        row={"relations":relations,"rank":{"strict_timestamp":[],"same_calendar_day":[["b.t0000",5]],"all_history":[["c.t0000",5000],["b.t0000",5]]}}
        e=evaluate(row,{"b.t0000","c.t0000"})
        self.assertEqual(e["arms"]["all_history"]["visible"],2)
        self.assertEqual(e["arms"]["all_history"]["hit8"],1)
        self.assertFalse(e["arms"]["all_history"]["complete8"])
        self.assertEqual(summarize([e])["cases_later_same_day"],1)

    def test_missing_source_not_counted_visible(self):
        _,relations=classify(self.record(),"2026-03-10T08:00:00+00:00")
        e=evaluate({"relations":relations,"rank":{k:[] for k in ("strict_timestamp","same_calendar_day","all_history")}},{"unknown"})
        self.assertEqual(e["required_by_relation"],{"missing":1})
        self.assertFalse(e["arms"]["all_history"]["complete_visible"])
