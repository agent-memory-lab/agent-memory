import random
import tempfile
from pathlib import Path
import unittest

from experiments.public_longmemeval import candidate_attribution as diag
from experiments.public_longmemeval import development_retrieval as dev


class AttributionContracts(unittest.TestCase):
    def test_mode_is_bound_to_distinct_protocol(self):
        for mode, protocol in (("raw", diag.RAW_PROTOCOL), ("turn-aligned", diag.PROTOCOL)):
            self.assertEqual(diag.protocol_for_mode(mode), protocol)
            self.assertEqual(diag.window_mode_for_run({"protocol": protocol, "window_mode": mode}), mode)
        for run in ({"protocol": diag.PROTOCOL, "window_mode": "raw"},
                    {"protocol": diag.RAW_PROTOCOL, "window_mode": "turn-aligned"},
                    {"protocol": diag.PROTOCOL}, {"window_mode": "raw"}):
            with self.assertRaises(ValueError):
                diag.window_mode_for_run(run)

    def test_union_projection_excludes_prefix_and_duplicate_occurrences(self):
        windows = {"a": {"text": "date:abcdef", "session_id": "s", "prefix_chars": 5, "body_start": 0},
                   "b": {"text": "date:ghijkl", "session_id": "s", "prefix_chars": 5, "body_start": 6},
                   "c": {"text": "date:abcdef", "session_id": "t", "prefix_chars": 5, "body_start": 0}}
        spans = {"a": [(0,8),(6,10)], "b": [(5,8)], "c": [(0,11)]}
        self.assertEqual(diag.original_turn_hits(spans, windows, {"s": [(0,12)]}), [(8,12)])
        for invalid in ({"a": [(0,12)]}, {"a": [(True,5)]}, {"missing": [(0,1)]}):
            with self.assertRaises(ValueError):
                diag.original_turn_hits(invalid, windows, {"s": [(0,12)]})

    def test_randomized_character_oracle(self):
        rng = random.Random(42)
        for _ in range(500):
            windows, spans, actual = {}, {}, set()
            pos = 0
            for i in range(4):
                prefix = "日期🙂" * rng.randint(1,4)
                body = "中xé🙂" * rng.randint(1,5)
                wid = str(i)
                text = prefix + body
                windows[wid] = {"text": text, "session_id": "s", "prefix_chars": len(prefix), "body_start": pos}
                spans[wid] = [tuple(sorted(rng.sample(range(len(text)+1),2))) for _ in range(rng.randrange(5))]
                for lo,hi in spans[wid]:
                    actual.update(pos+j-len(prefix) for j in range(max(lo,len(prefix)),hi))
                pos += len(body)
            lo,hi = sorted(rng.sample(range(pos+1),2))
            self.assertEqual(diag.original_turn_hits(spans,windows,{"s": [(lo,hi)]}),
                             [(len(actual.intersection(range(lo,hi))),hi-lo)])

    def test_whole_window_feasibility_distinguishes_joint_budget_and_candidate_bound(self):
        windows = {"a": {"text": "T:abcd", "session_id": "s", "prefix_chars": 2, "body_start": 0},
                   "b": {"text": "T:efgh", "session_id": "t", "prefix_chars": 2, "body_start": 0}}
        labels = {"s": [(0, 4)], "t": [(0, 4)]}
        whole = {"a": [(0, 6)], "b": [(0, 6)]}
        stages = {"candidate_exact": {"a": [(0, 6)], "b": [(2, 5)]},
                  "packing_input_upper_bound": whole}
        report = diag.whole_window_feasibility(windows, stages, labels, budget=4, limit=2)
        self.assertEqual(report["exact_whole"]["max_joint_full_turns"], 1)
        self.assertEqual(report["optimistic_whole"]["max_joint_full_turns"], 2)
        report = diag.whole_window_feasibility(windows, stages, labels, budget=2, limit=2)
        self.assertEqual(report["optimistic_whole"]["max_joint_full_turns"], 1)
        report = diag.whole_window_feasibility(windows, stages, labels, budget=4, limit=1)
        self.assertEqual(report["optimistic_whole"]["max_joint_full_turns"], 1)

    def test_blind_joint_full_pool_can_retain_complementary_whole_evidence(self):
        from agent_memory.retrieval.packing import token_estimate
        windows = {wid: {"text": body, "session_id": wid} for wid, body in
                   (("a", "orchid"), ("b", "orchid again"), ("c", "hotel"), ("d", "orchid hotel"))}
        ranked = {wid: [(0, len(windows[wid]["text"]))] for wid in ("a", "b", "c")}
        ranked["d"] = [(0, 3)]  # Never reconstruct the unseen remainder.
        budget = token_estimate("orchid") + token_estimate("hotel")
        report = diag.blind_joint_shadow("orchid hotel", windows, ranked, ranked, budget=budget, limit=2)
        self.assertEqual(set(report["prefix"]["delivery"]["window_spans"]), {"a"})
        self.assertEqual(set(report["full"]["delivery"]["window_spans"]), {"a", "c"})
        self.assertEqual(report["full"]["lexical_anchors_covered"], 2)
        self.assertEqual(report["full"]["delivery"]["estimated_content_tokens"], budget)
        self.assertNotIn("d", report["full"]["delivery"]["window_spans"])
        with self.assertRaises(ValueError):
            diag.blind_joint_shadow("orchid hotel", windows, ranked, {"a": ranked["a"]}, budget=budget, limit=2)

    def test_rank_ablation_separates_rank_preservation_from_coverage(self):
        from agent_memory.retrieval.packing import token_estimate
        windows = {wid: {"text": body, "session_id": wid} for wid, body in
                   (("a", "orchid"), ("b", "orchid"), ("c", "hotel"), ("d", "orchid hotel"))}
        ranked = {wid: [(0, len(windows[wid]["text"]))] for wid in ("a", "b", "c")}
        ranked["d"] = [(0, 3)]
        budget = 2 * token_estimate("orchid")
        old = diag.blind_joint_shadow("orchid hotel", windows, ranked, ranked, budget=budget, limit=2)
        report = diag.blind_joint_shadow("orchid hotel", windows, ranked, ranked,
                                         budget=budget, limit=2, rank_ablation=True)
        self.assertEqual({k: report[k] for k in old}, old)
        self.assertEqual(set(report["full"]["delivery"]["window_spans"]), {"a", "c"})
        for arm in ("rank", "rank_guarded"):
            self.assertEqual(set(report[arm]["delivery"]["window_spans"]), {"a", "b"})
            self.assertEqual(report[arm]["delivery"]["estimated_content_tokens"], budget)
        self.assertIsNone(report["rank"]["solver_exact"])
        self.assertEqual(report["rank"]["lexical_anchors_covered"], 1)
        self.assertEqual(report["full"]["lexical_anchors_covered"], 2)
        with self.assertRaises(ValueError):
            diag.blind_joint_shadow("orchid hotel", windows, ranked, ranked, rank_ablation="yes")

    def test_conservative_attribution(self):
        self.assertEqual(diag.classify(0,0,0,10), "absent_from_packing_input_windows")
        self.assertEqual(diag.classify(3,5,3,10), "packing_input_windows_insufficient_for_full_turn")
        self.assertEqual(diag.classify(10,10,5,10), "candidate_full_but_not_delivered_full")
        self.assertEqual(diag.classify(3,10,5,10), "available_window_bound_not_exact_candidate_full")
        self.assertEqual(diag.classify(0,10,10,10), "delivered_full")
        for args in ((2,1,0,10),(1,2,3,10),(1,11,0,10)):
            with self.assertRaises(ValueError):
                diag.classify(*args)

    def test_no_partial_or_unauthorized_trace(self):
        trace = {"identity_guard": "current_authorized_snapshot", "truncated": False,
                 "count": 1, "items": [{"id":"a", "kind":"event"}]}
        self.assertEqual(diag.upper_bound(trace, {"a":{"text":"abc"}}), {"a":[(0,3)]})
        for change in ({"count":2},{"truncated":True},{"identity_guard":"other"}):
            with self.assertRaises(ValueError):
                diag.upper_bound({**trace,**change}, {"a":{"text":"abc"}})


class ActualKernelIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_recorder_preserves_real_native_delivery(self):
        record = {"case_id":"fixture", "sessions": [
            {"source_id":f"session-{i:04d}", "occurred_at":"2025-01-01T00:00:00+00:00",
             "turns":[{"role":"user", "content":f"Orchid caretaker record {i}. " * 30}]}
            for i in range(12)]}
        for mode in dev.WINDOW_MODES:
            with self.subTest(mode=mode):
                windows = dev.make_windows(record, window_mode=mode)
                with tempfile.TemporaryDirectory() as tmp:
                    baseline = await dev.native_arm("orchid caretaker", windows, Path(tmp)/"baseline.db")
                    report = await diag.retrieve_case("orchid caretaker", windows, Path(tmp)/"instrumented.db")
                for key in ("ranking","window_spans","delivered_items","estimated_content_tokens","delivered_window_chars"):
                    self.assertEqual(baseline[key], report["delivery"][key])
                self.assertTrue(report["stages"]["candidate_exact"])
                self.assertEqual(report["stages"]["delivered_exact"], baseline["window_spans"])
                self.assertEqual(report["stages"]["candidate_exact"],report["stages"]["reranked_exact"])
