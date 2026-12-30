"""Contract only: no benchmark labels or model calls."""
from collections import Counter
from copy import deepcopy
import unittest

from experiments.public_longmemeval import v8_append_real_qa as real
from experiments.public_longmemeval import v8_append_control_preflight as preflight


class TestAppendRealQA(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="case", question="What color did I choose?",
                      question_date="2024-06-02T00:00:00+00:00")
        self.rec = dict(case_id="case", sessions=[
            dict(source_id="s1", occurred_at="2024-05-01T00:00:00+00:00",
                 turns=[dict(role="user", content="I chose blue."),
                        dict(role="user", content="Correction: I chose teal.")]),
            dict(source_id="s2", occurred_at="2024-07-01T00:00:00+00:00",
                 turns=[dict(role="user", content="I chose amber.")])])
        self.pool = real.qa.projection(self.rec, self.q["question_date"])
        self.keys = list(self.pool)
        self.physical = Counter()

    def count(self, prompt):
        return len(prompt) // 3 + 1

    def select(self, left, right):
        return dict(case_id="case", ranked=self.keys,
                    direct={"2048": preflight.packet(self.q, self.pool, left, self.count, real.LIMIT)},
                    append={"2048": preflight.packet(self.q, self.pool, right, self.count, real.LIMIT)})

    def predict(self, prompt):
        n = self.count(prompt)
        self.physical.update(calls=1, input=n, output=4)
        return "1: teal", n, 4

    def run_capture(self, selected):
        return real.capture_case(self.q, self.rec, selected, self.count, self.predict, self.physical)

    def test_equal_packets_share_physical_call(self):
        selected = self.select(self.keys, self.keys)
        row = self.run_capture(selected)
        self.assertEqual(row["physical"]["calls"], 1)
        self.assertEqual(row["arms"]["control"], row["arms"]["guided"])
        self.assertNotIn("amber", str(row))

    def test_changed_packet_has_two_bound_calls(self):
        selected = self.select(self.keys[:1], self.keys)
        row = self.run_capture(selected)
        self.assertEqual(row["physical"]["calls"], 2)
        self.assertNotEqual(row["arms"]["control"]["seal_sha"], row["arms"]["guided"]["seal_sha"])
        self.assertEqual(real.validate_case(self.q, self.rec, selected, row, self.count), row)

    def test_rejects_mutated_prompt_digest_and_invalid_usage(self):
        selected = self.select(self.keys, self.keys)
        bad = deepcopy(selected)
        bad["append"]["2048"]["sha256"] = "0"*64
        with self.assertRaises(ValueError):
            self.run_capture(bad)
        self.assertEqual(self.physical["calls"], 0)
        row = self.run_capture(selected)
        bad = deepcopy(row)
        bad["physical"]["calls"] += 1
        with self.assertRaises(ValueError):
            real.validate_case(self.q, self.rec, selected, bad, self.count)

    def test_rejects_invisible_source_and_over_budget(self):
        selected = self.select(self.keys, self.keys)
        bad = deepcopy(selected)
        bad["append"]["2048"]["keys"].append("s2.t0000")
        with self.assertRaises(ValueError):
            self.run_capture(bad)
        bad = deepcopy(selected)
        bad["append"]["2048"]["tokens"] = 2049
        with self.assertRaises(ValueError):
            self.run_capture(bad)
        self.assertEqual(self.physical["calls"], 0)


if __name__ == "__main__":
    unittest.main()
