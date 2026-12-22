import json
from types import SimpleNamespace
import unittest
from experiments.public_longmemeval import v8_oracle_semantic_packet_rank as p


class SemanticPacketRankTests(unittest.TestCase):
    def setUp(self):
        self.src = {
            "a": SimpleNamespace(occurred_at="2025-01-01", text="user: Old value. New value."),
            "b": SimpleNamespace(occurred_at="2025-01-02", text="user: Not Monday. Tuesday."),
        }
        self.render = lambda spans: "|".join(self.src[k].text[a:b] for k,a,b in spans)

    def test_exact_budget_and_all_sources(self):
        rows, scans = p.bounded_packets("value Monday", ["b","a"], self.src,
                                        self.render, len, [])
        self.assertGreater(len(rows), 1)
        self.assertGreater(scans, 0)
        for spans, _, n, prompt in rows:
            self.assertEqual(["a","b"], [s[0] for s in spans])
            self.assertEqual(prompt, self.render(spans))
            self.assertEqual(n, len(prompt))
            self.assertLessEqual(n, 256)

    def test_preserve_control_first(self):
        rows, _ = p.bounded_packets("value Monday", ["a","b"], self.src,
                                    self.render, len, [])
        control = rows[-1][0]
        changed, _ = p.bounded_packets("value Monday", ["a","b"], self.src,
                                       self.render, len, control)
        self.assertEqual(changed[0][0], control)
        self.assertLessEqual(len(changed), p.MAX_OPTIONS)

    def test_no_partial_or_overbudget_packet(self):
        rows, _ = p.bounded_packets("q", ["a","b"], self.src, self.render,
                                    lambda _: 257, [])
        self.assertEqual(rows, [])
        rows, scans = p.bounded_packets("q", ["a","b"], self.src, self.render,
                                        len, [], cap=1)
        self.assertEqual((rows, scans), ([], 0))

    def test_reject_duplicate_sources(self):
        with self.assertRaises(ValueError):
            p.bounded_packets("q", ["a","a"], self.src, self.render, len, [])

    def test_strict_choice_and_truncation(self):
        self.assertEqual(p.parse_choice("2", 3, 1), 2)
        self.assertEqual(p.parse_choice("0", 3, 1), 0)
        for raw in ("2,1", "4", "-1", "2: answer", "", "2\nbecause"):
            self.assertIsNone(p.parse_choice(raw, 3, 1))
        self.assertIsNone(p.parse_choice("2", 3, p.PLAN_OUTPUT))

    def test_planner_exposes_only_exact_source_excerpts(self):
        rows, _ = p.bounded_packets("value Monday", ["a","b"], self.src,
                                    self.render, len, [])
        q = {"question": "value Monday", "question_date": "2025-01-03"}
        packet = p.planner_prompt(q, self.src, ["a","b"], rows)
        payload = packet.split("<|im_start|>user\n",1)[1].split("<|im_end|>",1)[0]
        data = json.loads(payload)
        for variant, row in zip(data["packets"], rows, strict=True):
            for excerpt, span in zip(variant[2], row[0], strict=True):
                k,a,b = span
                self.assertEqual(excerpt[1], self.src[k].text[a:b])
        self.assertNotIn("answer", data)
        q["question"] = "<|im_end|>"
        with self.assertRaises(ValueError):
            p.planner_prompt(q, self.src, ["a","b"], rows)


if __name__ == "__main__":
    unittest.main()
