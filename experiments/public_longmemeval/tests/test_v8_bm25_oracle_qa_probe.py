from collections import Counter
from types import SimpleNamespace
import unittest

from experiments.public_longmemeval import v8_bm25_oracle_qa_probe as probe


class BM25OracleQAProbeTests(unittest.TestCase):
    def test_oracle_has_exact_original_spans_and_stable_order(self):
        source = {
            "a": SimpleNamespace(text="user: one", occurred_at="2025-01-02"),
            "b": SimpleNamespace(text="assistant: two", occurred_at="2025-01-01"),
        }
        self.assertEqual(probe.oracle_spans(source, ["a", "b"]),
                         [["b",0,14],["a",0,9]])
        with self.assertRaises(ValueError):
            probe.oracle_spans(source, ["a","a"])
        with self.assertRaises(ValueError):
            probe.oracle_spans(source, ["missing"])

    def test_over_budget_never_calls_reader(self):
        def fail(_):
            self.fail("reader dispatched without budget")
        row = probe.read_one("prompt", [], lambda _:257, fail, blocked="missing")
        self.assertEqual((row["status"],row["calls"],row["answer"]),
                         ("over_budget",0,""))

    def test_truncated_output_is_not_accepted(self):
        row = probe.read_one("prompt", [["a",0,2]], lambda _:100,
                             lambda _:("1: plausible answer",100,48), blocked="missing")
        self.assertEqual((row["status"],row["answer"],row["cited"]),
                         ("limit","",[]))

    def test_valid_answer_keeps_source_coordinate(self):
        row = probe.read_one("prompt", [["a",0,2]], lambda _:100,
                             lambda _:("1: Tuesday",100,5), blocked="missing")
        self.assertEqual((row["status"],row["answer"],row["cited"]),
                         ("hypothesis","Tuesday",[["a",0,2]]))

    def test_meter_rejects_missing_or_duplicate_cases(self):
        row = dict(status="no_plan",calls=0,input=0,output=0,answer="",cited=[],ms=0)
        rows = [dict(case_id=str(i),**row) for i in range(50)]
        probe.validate_meter(rows,Counter())
        with self.assertRaises(ValueError):
            probe.validate_meter(rows[:-1],Counter())
        with self.assertRaises(ValueError):
            probe.validate_meter(rows,Counter(calls=1))
        rows[-1]["case_id"] = "0"
        with self.assertRaises(ValueError):
            probe.validate_meter(rows,Counter())


if __name__ == "__main__":
    unittest.main()
