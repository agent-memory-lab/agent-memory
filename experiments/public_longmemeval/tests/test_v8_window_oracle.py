import itertools
import json
import random
import unittest
from hashlib import sha256
from unittest.mock import Mock, patch

from experiments.public_longmemeval import v8_selection as selection
from experiments.public_longmemeval import v8_window_oracle as oracle
from agent_memory.retrieval.packing import token_estimate


def window(body, start=0, session="s"):
    return {"text": "T:" + body, "prefix_chars": 2, "body_start": start, "session_id": session}


def whole(windows):
    return {wid: [[0, len(row["text"])]] for wid, row in windows.items()}


def fixture(*messages):
    sessions = [dict(source_id=f"s{i}", occurred_at="2025-04-01",
                     turns=[dict(role=role, content=body)])
                for i, (role, body) in enumerate(messages)]
    windows = selection.dev.make_windows(dict(case_id="case", sessions=sessions), window_mode="turn-aligned")
    return sessions, windows, list(windows)


class SelectionTests(unittest.TestCase):
    def test_interleave_respects_roles_no_match_and_pool_order(self):
        sessions, ws, ids = fixture(("user", "first"), ("assistant", "second"),
                                    ("assistant", "user: orchid " + "orchid " * 6),
                                    ("user", "an orchid is budding in the garden"))
        arms = selection.select("orchid", sessions, ws, whole(ws), {})
        self.assertEqual([v[0] for v in arms["rank"]], ids)
        self.assertEqual([v[0] for v in arms["turn"]], [ids[0], ids[2], ids[1], ids[3]])
        self.assertEqual([v[0] for v in arms["user_turn"]], [ids[0], ids[3], ids[1], ids[2]])
        for spans in selection.select("unused", sessions, ws, whole(ws), {}).values():
            self.assertEqual(spans, arms["rank"])

    def test_no_out_of_pool_terms_or_speaker_headers(self):
        sessions, ws, ids = fixture(("assistant", "one"), ("assistant", "two"),
                                    ("user", "x" * 3000 + " orchid"))
        pool = whole(ws)
        del pool[ids[-1]]
        arms = selection.select("orchid user", sessions, ws, pool, {})
        for spans in arms.values():
            self.assertEqual([v[0] for v in spans], ids[:-1])
        with self.assertRaisesRegex(ValueError, "native span"):
            selection.select("x", sessions, ws, pool, whole(ws))

    def test_preserve_exact_native_piece_under_tight_budget(self):
        sessions, ws, ids = fixture(("user", "first choice" * 10), ("user", "更正🙂"))
        k = ids[1]
        end = len(ws[k]["text"])
        cap = token_estimate(ws[ids[0]]["text"])
        with patch.object(selection.dev, "TOKEN_BUDGET", cap):
            arms = selection.select("first", sessions, ws, whole(ws), {k: [[end-3, end]]})
            self.assertEqual(arms["turn"][0][0], ids[0])
            self.assertEqual(arms["guarded"], [[k, end-3, end]])
            self.assertEqual(oracle.delivery(arms["guarded"], ws)["estimated_content_tokens"], 3)
            clipped = selection.select("first", sessions, ws, whole(ws), {k: [[end-2, end]]})
            self.assertEqual(clipped["guarded"], arms["turn"])

    def test_skip_expensive_window_enforce_item_cap_and_deduplicate(self):
        sessions, ws, ids = fixture(("user", "one"), ("user", "orchid " * 90),
                                    *[("assistant", "other")] * 15)
        with patch.object(selection.dev, "TOKEN_BUDGET", 100):
            for spans in selection.select("orchid", sessions, ws, whole(ws), {}).values():
                self.assertNotIn(ids[1], [v[0] for v in spans])
                self.assertEqual(len({v[0] for v in spans}), 10)
                self.assertLessEqual(oracle.delivery(spans, ws)["estimated_content_tokens"], 100)

    def test_excerpt_upgrades_once_only_when_it_fits(self):
        sessions, ws, ids = fixture(("user", "first"), ("user", "last"))
        a, b = ids
        end = len(ws[b]["text"])
        total = sum(token_estimate(w["text"]) for w in ws.values())
        native = {b: [[end-4, end]]}
        for cap, start in ((total, 0), (total-1, end-4)):
            with self.subTest(cap=cap), patch.object(selection.dev, "TOKEN_BUDGET", cap):
                spans = selection.select("last", sessions, ws, whole(ws), native)["excerpts"]
                self.assertEqual(spans, [[b, start, end], [a, 0, len(ws[a]["text"])]])
                self.assertLessEqual(oracle.delivery(spans, ws)["estimated_content_tokens"], cap)

    def test_preserve_both_pieces_of_one_long_turn(self):
        sessions, ws, ids = fixture(("user", "x" * 2200))
        self.assertEqual(len(ids), 2)
        native = whole(ws)
        for k in ids:
            native[k][0][0] = ws[k]["prefix_chars"]
        selected = selection.select("unmatched", sessions, ws, whole(ws), native)["guarded"]
        self.assertEqual(selected, [[k, *native[k][0]] for k in ids])
        spans = oracle.delivery(selected, ws)["window_spans"]
        self.assertEqual(oracle.ca.original_turn_hits(spans, ws, {"s0": [(6, 2206)]}), [(2200, 2200)])

    def test_candidate_order_duplicates_and_identity_are_checked(self):
        info = dict(split="development", window_mode="turn-aligned", cases=50,
                    prepared_manifest_sha256="m", dataset_revision=selection.DATASET_REVISION,
                    dataset_sha256=selection.DATASET_SHA256, estimated_content_token_cap=2048,
                    item_limit=10, window_token_cap=512, model_calls=0, model_tokens=0,
                    model_api_cost_usd=0, core_identity=dict(git_revision="abc"))
        pool = {"b": [[0, 3]], "a": [[0, 2]]}
        stages = {s: pool.copy() for s in selection.ca.STAGES}
        row = {key: {} for key in selection.DELIVERY}
        row["window_spans"] = pool
        trace = dict(info, protocol=selection.ca.PROTOCOL, rows=[dict(case_id="x", stages=stages, delivery=row)])
        run = dict(info, protocol=selection.dev.ALIGNED_PROTOCOL,
                   rows=[dict(row, case_id="x", arm=a) for a in selection.dev.ARMS])
        expected = [["x", *[list(pool.items())] * 3, row, row]]
        digest = sha256(json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with patch.object(selection, "CONTROL_SHA256", digest):
            selection.controls(trace, run, {"x"}, "m")
            with self.assertRaisesRegex(ValueError, "duplicate"):
                selection.controls(trace, dict(run, rows=run["rows"] * 2), {"x"}, "m")
            with self.assertRaisesRegex(ValueError, "revisions"):
                selection.controls(trace, dict(run, core_identity=dict(git_revision="other")), {"x"}, "m")
            stages["reranked_exact"] = dict(reversed(pool.items()))
            with self.assertRaisesRegex(ValueError, "pool order"):
                selection.controls(trace, run, {"x"}, "m")

    def test_reject_tampered_selections_before_opening_gold(self):
        selections = Mock()
        selections.read_bytes.return_value = b'{"rows":{"x":[]}}'
        with patch.object(oracle, "freeze", return_value=({"rows": {}}, {}, {})), \
                patch.object(oracle.dev, "pinned_inputs") as gold:
            with self.assertRaisesRegex(ValueError, "selection or input changed"):
                oracle.audit(None, None, None, None, selections)
            gold.assert_not_called()


class WindowOracleTests(unittest.TestCase):
    def test_turn_transitions_distinguish_hidden_swaps_and_partial_loss(self):
        before = [(4, 4), (4, 4), (4, 4), (1, 4), (0, 4), (1, 4)]
        after = [(4, 4), (2, 4), (0, 4), (4, 4), (4, 4), (0, 4)]
        self.assertEqual(oracle.turn_transitions(before, after), dict(
            retained_full=1, lost_full_to_partial=1, lost_full_to_absent=1,
            gained_full_from_partial=1, gained_full_from_absent=1, neither_full=1))

    def test_turn_transitions_reject_misaligned_lengths_and_coordinates(self):
        for before, after in (
            ([(1, 2)], []), ([(1, 2)], [(3, 3)]),
            ([(3, 2)], [(1, 2)]), ([(0, 0)], [(0, 0)]),
        ):
            with self.subTest(before=before, after=after), self.assertRaises(ValueError):
                oracle.turn_transitions(before, after)


    def test_shared_sources_clustered_and_case_weights_equal(self):
        cases = [dict(case_id=i, turns=n, candidate_full=n, whole_window_max=n,
                      scores={k: dict(full=h, recall=1, tokens=5)
                              for k, h in (("native", 0), ("bm25", n), ("turn", 1))})
                 for i, n in enumerate([1, 2, 4])]
        metrics = oracle.summarize(cases, {0: ["x"], 1: ["y"], 2: ["x", "y"]})["turn"]
        self.assertAlmostEqual(metrics["case_macro"], (1 + 0.5 + 0.25) / 3)
        self.assertEqual(metrics["vs_native"]["source_clusters"], 1)
        self.assertEqual(metrics["vs_bm25"]["regressed"], 2)
        self.assertEqual(metrics["vs_native"]["improved"], 3)

    def test_split_turn_shared_cost_and_occurrence_identity(self):
        windows = {"a": window("abc"), "b": window("中🙂xyz", 3), "c": window("abc", session="other")}
        labels = {"s": [(1, 5), (6, 8)]}
        pool = whole(windows)
        cost = sum(token_estimate(windows[key]["text"]) for key in ("a", "b"))
        result = oracle.feasibility(windows, pool, labels, budget=cost, limit=2)
        self.assertEqual(result, (2, 2, 2, cost))
        self.assertEqual(oracle.feasibility(windows, pool, labels, budget=cost-1)[1], 1)
        self.assertEqual(oracle.feasibility(windows, pool, labels, limit=1)[1], 1)
        del pool["a"]
        self.assertEqual(oracle.feasibility(windows, pool, labels)[:2], (1, 1))

    def test_reject_partial_duplicate_foreign_and_invalid_spans(self):
        windows = {"a": window("abcd")}
        for spans in ({"a": [[1, 6]]}, {"a": [[0, 6], [0, 6]]},
                      {"b": [[0, 6]]}, {"a": [[False, 6]]}):
            with self.subTest(spans=spans), self.assertRaises(ValueError):
                oracle.feasibility(windows, spans, {"s": [(0, 4)]})
        for labels in ({"s": [(0, 5)]}, {"s": [(-1, 1)]}, {"s": [(1, 1)]}, {"x": [(1, 2)]}):
            with self.subTest(labels=labels), self.assertRaises(ValueError):
                oracle.feasibility(windows, whole(windows), labels)

    def test_exhaustive_window_subsets(self):
        rng = random.Random(34)
        for _ in range(150):
            n = rng.randint(1, 7)
            windows = {i: window("中abc" if rng.randrange(2) else "abcd", i * 4) for i in range(n)}
            pool = whole({i: row for i, row in windows.items() if rng.randrange(4)})
            turns = [sorted(rng.sample(range(4 * n + 1), 2)) for _ in range(rng.randint(1, 5))]
            limit, budget = rng.randrange(5), rng.randrange(12)
            best = 0
            for k in range(limit + 1):
                for subset in itertools.combinations(pool, k):
                    if sum(token_estimate(windows[i]["text"]) for i in subset) <= budget:
                        best = max(best, sum(all(i // 4 in subset for i in range(a, b)) for a, b in turns))
            self.assertEqual(oracle.feasibility(windows, pool, {"s": turns}, budget=budget, limit=limit)[1], best)


class ReplacementStepTests(unittest.TestCase):
    def test_transient_loss_and_final_loss_with_split_turn(self):
        windows = {"a": window("ab"), "b": window("cd", 2),
                   "c": window("noise", session="other"), "d": window("yes", session="third")}
        pool = whole(windows)
        labels = {"s": [(0, 4)], "third": [(0, 3)]}
        trace = dict(pool_size=4, budget=2048, limit=3, initial=[0, 1, 3],
                     steps=[dict(removed=[0], added=[2]), dict(removed=[3], added=[0])],
                     final=[0, 1, 2])
        before = {k: pool[k] for k in ("a", "b", "d")}
        after = {k: pool[k] for k in ("a", "b", "c")}
        result = oracle.replacement_step_attribution(trace, pool, windows, labels, before, after)
        self.assertEqual(result["initially_full_ever_lost"], 2)
        self.assertEqual(result["initially_full_lost_then_restored"], 1)
        self.assertEqual(result["initially_full_finally_lost"], 1)
        self.assertEqual(result["steps"][0]["lost_full_to_partial"], 1)
        self.assertEqual(result["steps"][1]["gained_full_from_partial"], 1)
        self.assertEqual(result["steps"][1]["lost_full_to_absent"], 1)
        for altered in (dict(trace, initial=[False, 1, 3]), dict(trace, final=[0, 1]),
                        dict(trace, limit=2), dict(trace, steps=[dict(removed=[2], added=[0])])):
            with self.subTest(altered=altered), self.assertRaises(ValueError):
                oracle.replacement_step_attribution(altered, pool, windows, labels, before, after)
