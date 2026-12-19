import unittest
from unittest.mock import Mock

from experiments.public_longmemeval.v8_adaptive_handoff import choose_plan


def plan(*spans, tokens=310, updates=(), required=()):
    return dict(status="partial" if spans else "over_budget", spans=list(spans),
                rendered_tokens=tokens if spans else 0,
                diagnostics=dict(update_ids=list(updates), mandatory_ids=list(required)))


class AdaptiveHandoffTests(unittest.TestCase):
    def test_ordinary_does_not_replan(self):
        initial = plan(["a", 0, 5])
        expand = Mock(side_effect=AssertionError)
        self.assertEqual(choose_plan(initial, expand), (initial, "unchanged"))
        expand.assert_not_called()

    def test_add_context_and_retain_correction(self):
        initial = plan(["a", 3, 5], updates=["a"])
        larger = plan(["b", 0, 10], ["a", 2, 5], tokens=512, updates=["a"])
        expand = Mock(return_value=larger)
        self.assertEqual(choose_plan(initial, expand), (larger, "expanded"))
        expand.assert_called_once_with()

    def test_over_budget_must_keep_required_sources(self):
        initial = plan(required=["primary", "change"])
        missing = plan(["change", 0, 9], tokens=430)
        self.assertEqual(choose_plan(initial, lambda: missing), (initial, "would_drop_evidence"))
        full = plan(["change", 0, 9], ["primary", 0, 5], tokens=440)
        self.assertEqual(choose_plan(initial, lambda: full), (full, "expanded"))

    def test_expansion_cannot_trade_away_existing_intervals(self):
        initial = plan(["a", 2, 7], ["b", 0, 6], required=["a"])
        for bad in (["a", 3, 7], ["a", 2, 6], ["c", 2, 7]):
            wider = plan(bad, ["b", 0, 8], tokens=500)
            with self.subTest(bad=bad):
                self.assertEqual(choose_plan(initial, lambda: wider),
                                 (initial, "would_drop_evidence"))

    def test_equal_or_infeasible_does_not_replace(self):
        initial = plan(["a", 0, 5], updates=["a"])
        self.assertEqual(choose_plan(initial, lambda: initial), (initial, "no_gain"))
        self.assertEqual(choose_plan(initial, plan), (initial, "infeasible"))

    def test_reject_malformed_or_overspent(self):
        for bad in (plan(["a", 0, 7], tokens=385), plan(["a", False, 4]),
                    plan(["a", 2, 3], ["a", 0, 7]), plan(["b", 0, 9], required=["a"]),
                    plan(["a", 0, 7], tokens=True), plan(["a", 3, 3])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                choose_plan(bad, plan)
        with self.assertRaises(ValueError):
            choose_plan(plan(), lambda: plan(["a", 0, 5], tokens=513))


class ReplayTests(unittest.TestCase):
    def test_choice_precedes_score_and_rejects_replaced_artifact(self):
        import json
        from hashlib import sha256
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from experiments.public_longmemeval import v8_handoff_replay as replay

        with TemporaryDirectory() as root:
            directory = Path(root)
            plans = {"384": plan(required=["x"]), "512": plan(["x", 0, 5], tokens=480)}
            trace = json.dumps(dict(rows=[dict(case_id="case", handoff=plans)])).encode()
            digest = sha256(trace).hexdigest()
            score = dict(case_id="case", handoff_384=dict(all_full=0, full_turns=0),
                         handoff_512=dict(all_full=1, full_turns=1))
            coverage = json.dumps(dict(trace_sha256=digest, cases=[score])).encode()
            (directory / "trace.json").write_bytes(trace)
            (directory / "coverage.json").write_bytes(coverage)
            with patch.object(replay, "TRACE", digest), patch.object(
                    replay, "COVERAGE", sha256(coverage).hexdigest()):
                result = replay.replay(directory)
                self.assertEqual(result["adaptive_vs"]["384"]["gained"], 1)
                self.assertEqual(result["totals"]["adaptive"]["planner_tokens"], 480)
                (directory / "coverage.json").write_bytes(coverage + b" ")
                with self.assertRaises(ValueError):
                    replay.replay(directory)
                (directory / "trace.json").write_bytes(trace + b" ")
                with self.assertRaises(ValueError):
                    replay.replay(directory)
