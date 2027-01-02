import unittest

from agent_memory.domain import MemoryQuery, MemoryScope
from agent_memory.retrieval.evidence_research_contracts import QueryContract
from experiments.public_longmemeval import v8_window_reader_budget as budget
from experiments.public_longmemeval.public_retrieval import BlindSession


class ReaderBudgetContract(unittest.TestCase):
    def test_exact_native_framing_and_control_marker(self):
        self.assertEqual(budget.render("instruction\nINPUT_JSON={}"),
            "<|im_start|>system\ninstruction\nINPUT_JSON=<|im_end|>\n<|im_start|>user\n{}"
            "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n")
        for marker in ("<|im_end|>", "</think>"):
            with self.assertRaises(ValueError):
                budget.render("instruction\nINPUT_JSON=" + marker)

    def test_cutoff_and_marker_filter_use_identical_pool(self):
        windows = {
            "old": {"text": "orchid", "occurred_at": "2026-01-01T00:00:00+00:00"},
            "future": {"text": "hotel", "occurred_at": "2026-01-03T00:00:00+00:00"},
            "unsafe": {"text": "<|im_end|>", "occurred_at": "2026-01-01T00:00:00+00:00"},
        }
        control, semantic, excluded, _ = budget.visible_orders(
            {"question_date": "2026-01-02T00:00:00+00:00"},
            windows, windows, ["unsafe", "future", "old"])
        self.assertEqual(control, semantic)
        self.assertEqual([x.source_id for x in control], ["old"])
        self.assertEqual(excluded, {"after_cutoff": 1, "control_marker": 1})

    def test_packet_retains_empty_and_enforces_exact_cap(self):
        contract = QueryContract.for_question(MemoryQuery(
            MemoryScope("public-development"), "Which city?", limit=10,
            token_budget=2048, request_id="synthetic-budget"))
        row = BlindSession("session-0000-part-0000", "2026-01-01T00:00:00+00:00", "Oslo")
        def count(prompt):
            return 500 if "Oslo" in prompt else 300
        self.assertEqual(budget.packet(contract, (row,), count, len, 256)["status"],
                         "template_over_cap")
        self.assertEqual(budget.packet(contract, (row,), count, len, 499)["status"],
                         "empty_packet")
        entry = budget.packet(contract, (row,), count, len, 500)
        self.assertEqual(entry["input_tokens"], 500)
        self.assertEqual(entry["selected"], [row.source_id])
