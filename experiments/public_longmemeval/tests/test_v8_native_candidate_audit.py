import tempfile
import unittest
from pathlib import Path

from experiments.public_longmemeval.v8_native_candidate_audit import replay, stage_counts


class NativeCandidateTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_sqlite_packing_loss_and_guarded_candidates(self):
        key = "case-test"
        record = {"case_id": key, "sessions": [{
            "source_id": "session-0000", "occurred_at": "2025-01-01T00:00:00+00:00",
            "turns": [{"role": "user", "content": "word " * 199 + str(i)} for i in range(8)],
        }]}
        ranking = [[f"session-0000.t{i:04d}", len("user: " + turn["content"])]
                   for i, turn in enumerate(record["sessions"][0]["turns"])]
        with tempfile.TemporaryDirectory() as root:
            result = await replay(Path(root) / "test.db", {"case_id": key, "question": "word"},
                                  record, ranking)
        required = {row[0] for row in ranking}
        default = stage_counts(ranking, "default8", result["arms"]["default8"], required)
        expanded = stage_counts(ranking, "candidate8", result["arms"]["candidate8"], required)
        self.assertGreater(default["packing_loss"], 0)
        self.assertEqual(default["guard_loss"], 0)
        self.assertEqual(expanded["guarded"], 8)
        self.assertEqual(expanded["packing_loss"], 0)

    def test_stage_denies_new_occurrence(self):
        ranking = [["a", 3]]
        trace = {"committed": ["a"], "packed": ["a"], "guarded": ["b"],
                 "dropped_items": 0, "dropped_chars": 0, "dropped_tokens": 0,
                 "estimated_tokens": 1}
        with self.assertRaises(ValueError):
            stage_counts(ranking, "default8", trace, {"a"})
