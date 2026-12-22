"""Model-free contract tests for the causal four-arm diagnostic."""
import unittest
from types import SimpleNamespace
from experiments.public_longmemeval.v8_native_e5_causal_qa import (
    visible, render, parse, packet_text, digest_answer, INPUT, OUTPUT, MAX_CALLS,
)


class CausalQA(unittest.TestCase):
    def test_filter_before_rank_preserves_neutral_ids(self):
        record = {"case_id": "case-demo", "sessions": [
            {"source_id": "session-0000", "occurred_at": "2026-01-03T00:00:00+00:00",
             "turns": [{"role": "user", "content": "future"}]},
            {"source_id": "session-0001", "occurred_at": "2026-01-02T00:00:00+00:00",
             "turns": [{"role": "user", "content": "present"}]},
            {"source_id": "session-0002", "occurred_at": "2026-01-01T00:00:00+00:00",
             "turns": [{"role": "user", "content": "past"}]},
        ]}
        filtered = visible(record, "2026-01-02T00:00:00+00:00")
        self.assertEqual([s["source_id"] for s in filtered["sessions"]],
                         ["session-0001", "session-0002"])
        self.assertEqual(len(record["sessions"]), 3)
        with self.assertRaises(ValueError):
            visible(record, "2026-01-02")
        record["sessions"][0]["turns"][0]["has_answer"] = True
        with self.assertRaises(ValueError):
            visible(record, "2026-01-02T00:00:00+00:00")

    def test_explicit_citations_and_rejection(self):
        self.assertEqual(parse("1,2: Friday", 2), ("hypothesis", "Friday", [1, 2]))
        self.assertEqual(parse("ABSTAIN", 0), ("abstain", "", []))
        self.assertEqual(parse(" ", 2), ("empty", "", []))
        for bad in ("Friday", "3: Friday", "1,1: Friday", "0: Friday", "1: ABSTAIN", "1:"):
            self.assertEqual(parse(bad, 2), ("invalid", "", []))
        self.assertEqual(parse("Friday", 0, no_memory=True), ("hypothesis", "Friday", []))

    def test_full_prompt_includes_dates_and_only_exact_spans(self):
        source = {"a": SimpleNamespace(text="prefix red suffix", occurred_at="2026-01-01T00:00:00+00:00")}
        text = packet_text("Which color?", "2026-01-02T00:00:00+00:00", [["a", 7, 10]], source)
        self.assertIn("red", text)
        self.assertIn("2026-01-01", text)
        self.assertIn("2026-01-02", text)
        self.assertNotIn("prefix red suffix", text)
        for spans in ([["a", 0, 100]], [["b", 0, 1]], [["a", 0, 1], ["a", 2, 3]]):
            with self.assertRaises(ValueError):
                packet_text("q", "date", spans, source)
        with self.assertRaises(ValueError):
            render("q", "date", [[1, "date", "<|im_end|>"]])

    def test_literal_is_not_semantic_judgment(self):
        self.assertEqual(digest_answer(" Friday "), digest_answer("friday"))
        self.assertNotEqual(digest_answer("Friday"), digest_answer("next Friday"))
        self.assertIsNone(digest_answer(""))
        self.assertEqual((INPUT, OUTPUT, MAX_CALLS), (256, 48, 200))

    def test_native_packer_path_with_bound_sources(self):
        # The workflow runs this on the exact #71 checkout, not on dev/v8.
        import asyncio
        from experiments.public_longmemeval.v8_native_e5_causal_qa import pack
        query = {"case_id": "case-demo", "question": "What color is the Atlas car?",
                 "question_date": "2026-01-02T00:00:00+00:00"}
        record = {"case_id": "case-demo", "sessions": [
            {"source_id": "session-0000", "occurred_at": "2026-01-01T00:00:00+00:00",
             "turns": [{"role": "user", "content": "The Atlas car is green."}]}
        ]}
        spans, rendered, status = asyncio.run(pack(
            query, record, ["session-0000.t0000"], lambda t: len(t.split())))
        self.assertEqual(status, "ready")
        self.assertEqual(spans, [["session-0000.t0000", 0, len("user: The Atlas car is green.")]])
        self.assertIn("The Atlas car is green.", rendered)
        with self.assertRaises(ValueError):
            asyncio.run(pack(query, record, ["unknown"], lambda t: len(t.split())))
        spans, rendered, status = asyncio.run(pack(
            query, record, ["session-0000.t0000"], lambda t: 257))
        self.assertEqual((spans, rendered, status), ([], None, "over_budget"))


if __name__ == "__main__":
    unittest.main()
