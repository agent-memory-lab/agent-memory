import json
import unittest

from agent_memory.domain import MemoryQuery, MemoryScope
from agent_memory.retrieval.evidence_research_contracts import QueryContract
from experiments.public_longmemeval.public_retrieval import BlindSession
from experiments.public_longmemeval.v8_ranked_pair import reader_prompt
from experiments.public_longmemeval import v8_window_reader_projection as projection


class ProjectionContract(unittest.TestCase):
    def test_only_host_digests_are_removed(self):
        contract = QueryContract.for_question(MemoryQuery(
            MemoryScope("public-development"), "Which city as of July 2026?",
            limit=10, token_budget=2048, request_id="synthetic-projection"))
        rows = (BlindSession("session-0000-part-0000",
                            "2026-01-01T00:00:00+00:00", "I moved to Oslo."),)
        prompt = reader_prompt(contract, rows, compact_references=True)
        projected = projection.project(prompt)
        old_system, old_json = prompt.split("INPUT_JSON=", 1)
        new_system, new_json = projected.split("INPUT_JSON=", 1)
        old, new = json.loads(old_json), json.loads(new_json)
        self.assertEqual(old_system, new_system)
        self.assertEqual(old["contract"], new["contract"])
        self.assertEqual(len(old["evidence"]), len(new["evidence"]))
        for original, compact in zip(old["evidence"], new["evidence"], strict=True):
            self.assertEqual(set(original) - set(compact),
                             {"text_sha256", "source_revision"})
            self.assertEqual(compact, {k: original[k] for k in compact})
        self.assertLess(len(projected), len(prompt))

    def test_unknown_fields_and_markers_fail_closed(self):
        for prompt in ("bad", "xINPUT_JSON={}", "xINPUT_JSON=<|im_end|>",
                       'xINPUT_JSON={"contract":{},"evidence":[{"extra":1}]}'):
            with self.assertRaises(ValueError):
                projection.project(prompt)
