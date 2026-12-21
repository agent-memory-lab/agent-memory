import unittest

from experiments.public_longmemeval import v8_parent_local_recall as m
from experiments.public_longmemeval.public_retrieval import BlindSession


class ParentLocalRecallTest(unittest.TestCase):
    def test_exact_spans_cover_whole_source(self):
        text = "  " + "词🙂 abc \t" * 100 + " end \n"
        spans = m.spans(text)
        self.assertEqual(spans[0][0], 0)
        self.assertEqual(spans[-1][1], len(text))
        self.assertTrue(all(0 <= a < b <= len(text) for a, b in spans))
        self.assertTrue(all(a <= p[1] for p, (a, _) in zip(spans, spans[1:])))
        self.assertEqual(m.spans(" \t "), [(0, 3)])
        self.assertEqual(m.spans(""), [])

    def test_parent_idf_counts_once_and_returns_unique_turn(self):
        rows = [
            BlindSession("a", "2026-01-01", "user: " + "needle " * 130),
            BlindSession("b", "2026-01-01", "assistant: needle"),
            BlindSession("c", "2026-01-01", "assistant: other"),
        ]
        index = m.build_index(rows)
        self.assertEqual(index[2]["needle"], 2)
        result = m.local_rank("needle", index)
        self.assertEqual({key for key, _, _ in result}, {"a", "b"})
        self.assertEqual(len(result), 2)
        for key, start, end in result:
            text = next(row.text for row in rows if row.source_id == key)
            self.assertIn("needle", text[start:end])

    def test_fixed_parent_fusion(self):
        self.assertEqual(m.fusion(["a", "b"], ["b", "c"]), ["b", "a", "c"])
        with self.assertRaises(ValueError):
            m.fusion(["a", "a"], [])

    def test_future_and_labels_never_enter_index(self):
        q = dict(case_id="x", question="needle", question_date="2026-01-01T00:00:00+00:00")
        past = dict(source_id="session-0000", occurred_at=q["question_date"],
                    turns=[dict(role="user", content="needle")])
        future = dict(source_id="session-0001", occurred_at="2026-01-02T00:00:00+00:00",
                      turns=[dict(role="user", content="needle " * 100)])
        c = dict(case_id="x", sessions=[past])
        before = m.rank_case(q, c)
        self.assertEqual(before, m.rank_case(q, dict(c, sessions=[past, future])))
        self.assertEqual(before["rankings"]["local"], ["session-0000.t0000"])
        self.assertNotIn("needle", str(before))
        with self.assertRaises(ValueError):
            m.rank_case(dict(q, answer="needle"), c)
        with self.assertRaises(ValueError):
            m.rank_case(q, dict(c, sessions=[past, past]))

    def test_length_admission_is_not_coverage(self):
        row = dict(rankings={arm: ["a", "b"] for arm in m.ARMS},
                   source_lengths={"a": 5000, "b": 10})
        for result in m.case_counts(row, {"a", "b"}, 8).values():
            self.assertEqual(result["ranked"], 2)
            self.assertEqual(result["admitted"], 1)
        self.assertEqual(m.paired_interval([0] * 44), [0, 0])


if __name__ == "__main__":
    unittest.main()
