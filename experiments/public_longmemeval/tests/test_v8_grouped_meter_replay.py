"""Independent contract checks; actual corpus replay runs only in the pinned workflow."""
import unittest
from types import SimpleNamespace

from experiments.public_longmemeval.v8_grouped_meter_replay import (
    choose_observed_plan, compact_chat, minute_packet, minute_stamp, same_required_sources, summarize,
)


class PairedMeter(unittest.TestCase):
    def test_utc_minute_round_trip_without_rounding(self):
        self.assertEqual(minute_stamp("2026-12-01T09:05:00+00:00"), "2026-12-01T09:05Z")
        for stamp in ("2026-12-01T09:05:07+00:00", "2026-12-01T09:05:00.000001+00:00",
                      "2026-12-01T09:05:00+08:00"):
            self.assertEqual(minute_stamp(stamp), stamp)
        for value in (True, "2026-12-01", "2026-12-01T09:05", "2026-12-01T09:05Z"):
            with self.assertRaises(ValueError):
                minute_stamp(value)

    def test_same_text_distinct_speaker_and_time_keep_ordinals(self):
        date = "2026-12-01T10:00:00+00:00"
        old = "2026-12-01T09:59:00+00:00"
        live = {"b": SimpleNamespace(role="assistant", text="assistant: user: 东", date=date),
                "a": SimpleNamespace(role="user", text="user: 东", date=old)}
        render = lambda *args: args
        spans = [("b", 11, 18), ("a", 0, 7)]
        self.assertEqual(minute_packet(render, "Q", date, spans, live),
                         ("Q", "2026-12-01T10:00Z", [
                             [1, "2026-12-01T10:00Z", "assistant", "user: 东"],
                             [2, "2026-12-01T09:59Z", "user: 东"]]))
        for bad in ([], [spans[0], spans[0]], [("a", False, 7)], [("a", 0, 8)]):
            with self.assertRaises(ValueError):
                minute_packet(render, "Q", date, bad, live)
        with self.assertRaises(ValueError):
            minute_packet(render, "Q", old, spans, live)
        live["b"].role = "user"
        with self.assertRaises(ValueError):
            minute_packet(render, "Q", date, spans, live)

    def test_minute_crossover_includes_regressions_but_not_unmeasured(self):
        rows = [{"plan": "mandatory_over_budget", "old": 257, "grouped": 270, "minute": 256},
                {"plan": "selected", "old": 256, "grouped": 270, "minute": 257},
                {"plan": "unmeasured", "old": None, "grouped": None}]
        result = summarize(rows)
        self.assertEqual((result["minute_measured"], result["minute_tokens"]), (2, 513))
        self.assertEqual((result["minute_recovered_fit"], result["minute_lost_fit"]), (1, 1))

    def test_selected_packet_is_not_last_attempt(self):
        packet = SimpleNamespace(citations=(1,), prompt="chosen", input_tokens=200)
        self.assertEqual(choose_observed_plan(packet, {}, {"chosen": 200, "last": 400}),
                         ("selected", "chosen", 200))
        with self.assertRaisesRegex(ValueError, "unobserved"):
            choose_observed_plan(packet, {}, {"last": 400})

    def test_blocked_mandatory_uses_last_attempt(self):
        packet = SimpleNamespace(citations=())
        trace = {"mandatory_status": "over_budget", "mandatory_tokens": 350}
        self.assertEqual(choose_observed_plan(packet, trace, {"first": 200, "group": 350}),
                         ("mandatory_over_budget", "group", 350))
        with self.assertRaisesRegex(ValueError, "identity drift"):
            choose_observed_plan(packet, trace, {"group": 350, "last": 351})

    def test_unmeasured_is_not_a_budget_failure(self):
        packet = SimpleNamespace(citations=())
        self.assertEqual(choose_observed_plan(packet, {}, {"first": 100}),
                         ("unmeasured", None, None))

    def test_same_required_sources_rejects_dropped_counter_source(self):
        a, b = SimpleNamespace(source_id="a"), SimpleNamespace(source_id="b")
        self.assertTrue(same_required_sources((((a,), (a, a)), ((b,),)), {"a", "b"}))
        self.assertFalse(same_required_sources((((a,),),), {"a", "b"}))
        self.assertFalse(same_required_sources((((a,), (b,)), ((b,),)), {"a", "b"}))
        self.assertFalse(same_required_sources((((a,),), ((b,),)), {"a"}))

    def test_compact_chat_has_full_envelope_and_metadata_contract(self):
        raw = '{"q":"When?","date":"2026-07-01","e":[["2026-06-01","user",[[1,"old"],[2,"new"]]]]}'
        wire = compact_chat(raw)
        self.assertTrue(wire.startswith("<|im_start|>system\n"))
        self.assertIn("Same-source excerpts may be nonadjacent", wire)
        self.assertIn("observation time,role", wire)
        self.assertIn("corrections, limits and times", wire)
        self.assertIn("<|im_start|>user\n" + raw + "<|im_end|>", wire)
        self.assertTrue(wire.endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n"))

    def test_compact_joint_fit_is_not_counted_as_a_renderer_recovery(self):
        rows = [{"plan": "mandatory_over_budget", "old": 400, "grouped": 410,
                 "compact": 380, "joint_status": "structural_fit", "joint_tokens": 210},
                {"plan": "mandatory_over_budget", "old": 300, "grouped": 310,
                 "compact": 250, "joint_status": "structural_fit", "joint_tokens": 230},
                {"plan": "mandatory_over_budget", "old": 400, "grouped": 410,
                 "compact": 390, "joint_status": "different_required_sources"},
                {"plan": "selected", "old": 250, "grouped": 270, "compact": 260}]
        s = summarize(rows)
        self.assertEqual((s["compact_recovered_fit"], s["compact_lost_fit"]), (1, 1))
        self.assertEqual((s["joint_blocked"], s["joint_structural_fit"], s["joint_extra_fit"]), (3, 2, 1))

    def test_paired_crossings_count_gains_and_losses(self):
        rows = [{"plan": "mandatory_over_budget", "old": 257, "grouped": 256},
                {"plan": "selected", "old": 255, "grouped": 260},
                {"plan": "unmeasured", "old": None, "grouped": None}]
        result = summarize(rows)
        self.assertEqual((result["cases"], result["measured"]), (3, 2))
        self.assertEqual((result["recovered_fit"], result["lost_fit"]), (1, 1))
        self.assertEqual(result["median_delta"], 2)
        self.assertEqual(result["reader_model_calls"], 0)


if __name__ == "__main__":
    unittest.main()
