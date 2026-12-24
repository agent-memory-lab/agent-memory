"""Independent contract checks; actual corpus replay runs only in the pinned workflow."""
import unittest
from types import SimpleNamespace

from experiments.public_longmemeval.v8_grouped_meter_replay import (
    choose_observed_plan, summarize,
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
