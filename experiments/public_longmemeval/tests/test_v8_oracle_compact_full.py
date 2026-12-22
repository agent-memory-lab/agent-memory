import unittest
from experiments.public_longmemeval.v8_oracle_compact_full import (
    compact, plan_packet, COMPACT,
)


class CompactFullTests(unittest.TestCase):
    system = "A deliberately lengthy system instruction. " * 20
    suffix = '<|im_start|>user\n{"q":"question","date":"2026-01-02T03:04:00+00:00","e":[[1,"2026-01-01T04:05:00+00:00","user: not yet."]]}<|im_end|>\n<|im_start|>assistant\n'

    def full(self):
        return "<|im_start|>system\n" + self.system + "<|im_end|>\n" + self.suffix

    def test_exact_payload_and_template_preserved(self):
        self.assertEqual(compact(self.full(), self.system),
                         "<|im_start|>system\n" + COMPACT + "<|im_end|>\n" + self.suffix)

    def test_unknown_prefix_fails_closed(self):
        with self.assertRaises(ValueError):
            compact(self.full(), "different")

    def test_only_newly_feasible(self):
        full = self.full()
        n, m, prompt = plan_packet(full, self.system,
                                   lambda t: 257 if t == full else 256)
        self.assertEqual((n, m), (257, 256))
        self.assertTrue(prompt.endswith(self.suffix))

    def test_still_over_and_previous_fit_not_sent(self):
        for n, m in ((300, 257), (256, 200)):
            full = self.full()
            self.assertEqual(plan_packet(full, self.system, lambda t: n if t == full else m),
                             (n, m, None))

    def test_invalid_meter_and_unavailable(self):
        self.assertEqual(plan_packet(None, self.system, len), (None, None, None))
        with self.assertRaises(ValueError):
            plan_packet(self.full(), self.system, lambda t: True)


if __name__ == "__main__":
    unittest.main()
