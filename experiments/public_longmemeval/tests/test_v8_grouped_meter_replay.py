"""Independent contract checks; actual corpus replay runs only in the pinned workflow."""
import unittest
from types import SimpleNamespace

from experiments.public_longmemeval.v8_grouped_meter_replay import (
    choose_observed_plan, compact_chat, same_required_sources, summarize,
)


class PairedMeter(unittest.TestCase):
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
