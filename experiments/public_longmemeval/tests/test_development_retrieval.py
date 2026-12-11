"""Contract tests and real native integration smoke; no network or model calls."""
import copy
from pathlib import Path
import tempfile
import unittest

from experiments.public_longmemeval import development_retrieval as dev


def windows():
    return {"a": {"session_id": "s1", "text": "abcdefghij"},
            "b": {"session_id": "s1", "text": "klmnop"},
            "c": {"session_id": "s2", "text": "qrstuv"}}


def piece(wid, text, lo, hi, total):
    return {"source_ids": [wid], "text": text, "source_chars": total,
            "source_span": {"unit": "characters", "start": lo, "end": hi}}


class EvidenceContracts(unittest.TestCase):
    def test_overlaps_deduplicate_and_not_full_source(self):
        result = dev.evidence_result([piece("a", "abcdef", 0, 6, 10),
                    piece("a", "efghij", 4, 10, 10),
                    {"source_ids": ["c"], "text": "qrstuv"}], windows(), len)
        self.assertEqual(result["ranking"], ["s1", "s2"])
        self.assertEqual(result["delivered_window_chars"], {"s1": 10, "s2": 6})
        self.assertEqual(result["session_window_chars"], {"s1": 16, "s2": 6})
        self.assertEqual(result["estimated_content_tokens"], 18)

    def test_invalid_evidence_is_not_credited(self):
        for item in ({"source_ids": ["missing"], "text": "abcdefghij"},
                     {"source_ids": ["a"], "text": "abc"},
                     piece("a", "zzz", 0, 3, 10),
                     piece("a", "abc", 0, 3, 11),
                     {"source_ids": ["a", "b"], "text": "abcdefghij"}):
            with self.subTest(item=item), self.assertRaises(ValueError):
                dev.evidence_result([item], windows(), len)

    def test_budget_limits(self):
        item = {"source_ids": ["a"], "text": "abcdefghij"}
        with self.assertRaises(ValueError):
            dev.evidence_result([item] * 11, windows(), len)
        with self.assertRaises(ValueError):
            dev.evidence_result([item], windows(), lambda _: 2049)

    def test_empty_selection_and_percentile(self):
        row = dev.evidence_result([], windows(), len)
        self.assertEqual(row["ranking"], [])
        self.assertEqual(row["delivered_window_chars"], {"s1": 0, "s2": 0})
        self.assertEqual(dev.percentile([5, 1, 3, 2, 4], .95), 5)
        self.assertEqual(dev.percentile([5, 1, 3, 2, 4], .5), 3)

    def test_malformed_union_bounds(self):
        for spans in [[(-1, 2)], [(2, 2)], [(0, 11)], [(True, 3)]]:
            with self.assertRaises(ValueError):
                dev.merged_length(spans, 10)

    def test_pair_validation_and_abstention(self):
        gold = {"one": {"original_source_map": {"x": ["s1"], "y": ["s2"]},
                        "answer_source_ids": ["s1"], "question_type": "synthetic", "abstention": False},
                "two": {"original_source_map": {"x": ["s1"], "y": ["s2"]},
                        "answer_source_ids": [], "question_type": "synthetic", "abstention": True}}
        run = {"protocol": dev.PROTOCOL, "split": "development", "cases": 2,
               "item_limit": dev.ITEM_LIMIT, "estimated_content_token_cap": dev.TOKEN_BUDGET,
               "window_token_cap": dev.CHUNK_BUDGET, "model_calls": 0, "model_tokens": 0,
               "model_api_cost_usd": 0, "rows": []}
        for cid in gold:
            for arm in dev.ARMS:
                selected = [{"source_ids": ["a"], "text": "abcdefghij"}] if arm == dev.ARMS[1] else []
                run["rows"].append({"case_id": cid, "arm": arm,
                    **dev.evidence_result(selected, windows(), len),
                    "ingest_seconds": .1, "retrieval_seconds": .2})
        report = dev.score_rows(run, gold)
        self.assertEqual(report["arms"][dev.ARMS[1]]["recall_all@10"], 1)
        self.assertEqual(report["arms"][dev.ARMS[1]]["gold_session_window_char_fraction"], 10/16)
        self.assertEqual(report["arms"][dev.ARMS[1]]["gold_sessions_fully_delivered"], 0)
        self.assertEqual(report["arms"][dev.ARMS[1]]["abstention_not_scored"], 1)
        self.assertEqual(len(report["paired_case_deltas"]), 1)
        ablation = copy.deepcopy(run)
        ablation["protocol"] = dev.ABLATION_PROTOCOL
        ablation["packing_versions"] = ["v2", "v2-atomic"]
        ablation["rows"].extend({**row, "arm": dev.ATOMIC_ARM} for row in run["rows"] if row["arm"] == dev.ARMS[1])
        result = dev.score_rows(ablation, gold)
        self.assertEqual(result["arms"][dev.ATOMIC_ARM], result["arms"][dev.ARMS[1]])
        self.assertTrue(all(value == 0 for value in result["packing_atomic_vs_v2_case_deltas"][0]["delta"].values()))
        invalid = copy.deepcopy(ablation); invalid["packing_versions"] = ["v2-atomic"]
        with self.assertRaises(ValueError):
            dev.score_rows(invalid, gold)
        ablation["rows"].pop()
        with self.assertRaises(ValueError):
            dev.score_rows(ablation, gold)
        missing = copy.deepcopy(run); missing["rows"].pop()
        with self.assertRaises(ValueError):
            dev.score_rows(missing, gold)
        divergent = copy.deepcopy(run); divergent["rows"][1]["session_window_chars"]["s1"] += 1
        with self.assertRaises(ValueError):
            dev.score_rows(divergent, gold)


class NativeIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_same_windows_and_verified_source_attribution(self):
        record = {"case_id": "synthetic", "sessions": [
            {"source_id": "session-0000", "occurred_at": "2025-01-01T00:00:00+00:00",
             "turns": [{"role": "user", "content": "The orchid caretaker is Mei."}]},
            {"source_id": "session-0001", "occurred_at": "2025-01-02T00:00:00+00:00",
             "turns": [{"role": "user", "content": "The train departs tomorrow."}]},
        ]}
        pool = dev.make_windows(record)
        question = "orchid caretaker"
        baseline = dev.bm25_arm(question, pool)
        with tempfile.TemporaryDirectory() as tmp:
            native = await dev.native_arm(question, pool, Path(tmp) / "memory.db")
            variant = await dev.native_arm(question, pool, Path(tmp) / "atomic.db", packing_version="v2-atomic")
        self.assertIn("session-0000", variant["ranking"])
        self.assertEqual(baseline["session_window_chars"], variant["session_window_chars"])
        self.assertLessEqual(variant["estimated_content_tokens"], dev.TOKEN_BUDGET)
        self.assertEqual(baseline["ranking"][0], "session-0000")
        self.assertIn("session-0000", native["ranking"])
        self.assertEqual(baseline["session_window_chars"], native["session_window_chars"])
        self.assertLessEqual(native["estimated_content_tokens"], dev.TOKEN_BUDGET)
        self.assertGreater(native["delivered_window_chars"]["session-0000"], 0)

    async def test_native_ties_repeat_with_neutral_window_ids(self):
        record = {"case_id": "synthetic-ties", "sessions": [
            {"source_id": f"session-{i:04d}", "occurred_at": "2025-01-01T00:00:00+00:00",
             "turns": [{"role": "user", "content": "Orchid caretaker record."}]}
            for i in range(12)
        ]}
        pool = dev.make_windows(record)
        with tempfile.TemporaryDirectory() as tmp:
            first = await dev.native_arm("orchid caretaker", pool, Path(tmp) / "first.db")
            second = await dev.native_arm("orchid caretaker", pool, Path(tmp) / "second.db")
        for key in ("ranking", "estimated_content_tokens", "delivered_items",
                    "session_window_chars", "delivered_window_chars"):
            self.assertEqual(first[key], second[key])
        self.assertTrue(first["ranking"])

    async def test_atomic_indexed_parents_skip_narrowed_variants(self):
        from unittest.mock import patch
        from agent_memory.retrieval import packing
        record = {"case_id": "synthetic-atomic", "sessions": [
            {"source_id": f"session-{i:04d}", "occurred_at": "2025-01-01T00:00:00+00:00",
             "turns": [{"role": "user", "content": f"Orchid caretaker record {i}. " + "A separate detail about gardening. " * 35}]}
            for i in range(12)
        ]}
        pool = dev.make_windows(record)
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(packing, "_indexed_event_variants", wraps=packing._indexed_event_variants) as probe:
                baseline = await dev.native_arm("orchid caretaker", pool, Path(tmp) / "baseline.db")
                self.assertGreater(probe.call_count, 0)
            with patch.object(packing, "_indexed_event_variants", side_effect=AssertionError("atomic policy narrowed an indexed parent")):
                atomic = await dev.native_arm("orchid caretaker", pool, Path(tmp) / "atomic.db", packing_version="v2-atomic")
        self.assertTrue(baseline["ranking"])
        self.assertTrue(atomic["ranking"])
        self.assertEqual(baseline["session_window_chars"], atomic["session_window_chars"])
        self.assertLessEqual(atomic["estimated_content_tokens"], dev.TOKEN_BUDGET)
        self.assertLessEqual(atomic["delivered_items"], dev.ITEM_LIMIT)
