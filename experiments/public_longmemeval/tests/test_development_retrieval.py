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


class TurnAlignedContracts(unittest.TestCase):
    def test_exact_coverage_and_real_message_boundaries(self):
        from agent_memory.retrieval.packing import token_estimate
        turns = [{"role": "user", "content": "a" * 32 + "\nassistant: fake"},
                 {"role": "assistant", "content": "中" * 130},
                 {"role": "user", "content": "b" * 20}]
        prefix = "[date] "
        chunks = list(dev.turn_aligned_chunks(turns, prefix=prefix, token_budget=32))
        parts = [t["role"] + ": " + t["content"] for t in turns]
        self.assertEqual("".join(c[len(prefix):] for c in chunks), "\n".join(parts))
        self.assertEqual(chunks[0], prefix + parts[0])
        self.assertTrue(all(c.startswith(prefix) and token_estimate(c) <= 32 for c in chunks))
        self.assertEqual(chunks, list(dev.turn_aligned_chunks(turns, prefix=prefix, token_budget=32)))

    def test_randomized_lossless_unicode_and_fit_turns(self):
        import random
        from agent_memory.retrieval.packing import token_estimate
        rng = random.Random(42)
        for _ in range(200):
            turns = [{"role": ("user", "assistant")[i % 2],
                      "content": "".join(rng.choices("ab中é🙂\n ", k=rng.randrange(0, 100)))}
                     for i in range(rng.randrange(1, 10))]
            prefix, cap = "[日期] ", rng.randrange(20, 70)
            parts = [t["role"] + ": " + t["content"] for t in turns]
            chunks = list(dev.turn_aligned_chunks(turns, prefix=prefix, token_budget=cap))
            self.assertEqual("".join(c[len(prefix):] for c in chunks), "\n".join(parts))
            self.assertTrue(all(token_estimate(c) <= cap and len(c) > len(prefix) for c in chunks))
            cursor, spans = 0, []
            for c in chunks:
                spans.append((cursor, cursor + len(c) - len(prefix)))
                cursor = spans[-1][1]
            cursor = 0
            for i, part in enumerate(parts):
                unit = ("\n" if i else "") + part
                if token_estimate(prefix + unit) <= cap:
                    self.assertTrue(any(lo <= cursor and hi >= cursor + len(unit) for lo, hi in spans))
                cursor += len(unit)

    def test_protocol_fail_closed(self):
        self.assertEqual(dev.window_mode_for_run({"protocol": dev.PROTOCOL}), "raw")
        self.assertEqual(dev.window_mode_for_run({"protocol": dev.ALIGNED_PROTOCOL, "window_mode": "turn-aligned"}), "turn-aligned")
        for protocol, mode in [(dev.PROTOCOL, "turn-aligned"), (dev.ALIGNED_PROTOCOL, "raw"), (dev.ALIGNED_PROTOCOL, "bogus")]:
            with self.assertRaises(ValueError):
                dev.window_mode_for_run({"protocol": protocol, "window_mode": mode})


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
        self.assertEqual(baseline["ranking"][0], "session-0000")
        self.assertIn("session-0000", native["ranking"])
        self.assertEqual(baseline["session_window_chars"], native["session_window_chars"])
        self.assertLessEqual(native["estimated_content_tokens"], dev.TOKEN_BUDGET)
        self.assertGreater(native["delivered_window_chars"]["session-0000"], 0)

    async def test_aligned_windows_actual_kernel_and_evaluator(self):
        from experiments.public_longmemeval.answer_turn_coverage import turn_coverage
        date = "2025-01-01T00:00:00+00:00"
        parts = ["unrelated " * 170, "The orchid caretaker is Mei. " * 15]
        record = {"case_id": "synthetic", "sessions": [
            {"source_id": "session-0000", "occurred_at": date, "turns": [
                {"role": "user", "content": parts[0]},
                {"role": "assistant", "content": parts[1]}]}]}
        pool = dev.make_windows(record, window_mode="turn-aligned")
        question = "orchid caretaker"
        baseline = dev.bm25_arm(question, pool)
        with tempfile.TemporaryDirectory() as tmp:
            native = await dev.native_arm(question, pool, Path(tmp) / "aligned.db")
        lo = len("user: " + parts[0] + "\nassistant: ")
        labels = {"session-0000": [(lo, lo + len(parts[1]))]}
        for row in (baseline, native):
            self.assertIn("session-0000", row["ranking"])
            self.assertLessEqual(row["estimated_content_tokens"], dev.TOKEN_BUDGET)
            result = turn_coverage(row, pool, labels)
            self.assertGreater(result["labelled_turn_any_fraction"], 0)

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
