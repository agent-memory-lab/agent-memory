"""Scope and budget invariants for the personal-report diagnostic."""

import json
import unittest
from dataclasses import replace

from experiments.public_longmemeval.v8_firsthand_plan import firsthand_plan
from experiments.public_longmemeval.v8_fragment_packet import Fragment, Source


class FirsthandPlanTest(unittest.TestCase):
    def setUp(self):
        self.date = "2025-01-02T14:59:00+00:00"
        self.live = {
            "a": Source("A", self.date, "user", "user: I paid 40 for the chair."),
            "b": Source(
                "B", self.date, "assistant", "assistant: Do not forget to check chair prices."
            ),
            "c": Source("C", self.date, "user", "user: Correction, the chair cost 30, except tax."),
        }
        self.a, self.b, self.c = [
            Fragment(k, s.revision, 0, len(s.text)) for k, s in self.live.items()
        ]
        self.native = (self.a, self.b, self.c)

    def plan(self, **kw):
        def render(q, date, rows):
            return json.dumps([q, date, rows])

        def count(wire):
            return 100 + len(json.loads(wire)[2]) * 78

        q = kw.pop("question", "How much did I pay for the chair?")
        return firsthand_plan(q, self.date, self.native, self.live, render, count, **kw)

    def test_scope_must_be_explicit_and_locked_sources_cannot_be_removed(self):
        self.assertIsNone(self.plan())
        self.assertIsNone(self.plan(personal=True, required=(self.b,)))
        result = self.plan(personal=True)
        self.assertEqual(result.refs, (self.a, self.c))
        self.assertEqual(result.tokens, 256)
        self.assertIn("except tax", result.prompt)
        self.assertIsNone(self.plan(personal=True, cap=255))

    def test_never_discard_an_explicit_assistant_correction(self):
        self.live["b"] = replace(
            self.live["b"], text="assistant: Correction, chair price was not final."
        )
        self.native = (self.a, self.c)
        self.assertIsNone(self.plan(personal=True, cap=200))

    def test_no_rewrite_of_a_feasible_plan_or_nonpersonal_question(self):
        self.assertIsNone(self.plan(question="What did we decide?", personal=True))
        self.native = (self.a, self.c)
        self.assertIsNone(self.plan(personal=True))

    def test_bad_version_and_missing_mandatory_user_change(self):
        with self.assertRaises(ValueError):
            self.plan(personal=True, required=(replace(self.a, revision="stale"),))
        self.native = (self.a, self.b)
        self.assertIsNone(self.plan(personal=True, cap=200))

    def test_untrusted_role_and_changed_snapshot(self):
        self.live["a"] = replace(self.live["a"], role="assistant")
        with self.assertRaises(ValueError):
            self.plan(personal=True)

    def test_snapshot_change_during_blocked_measurement_is_fatal(self):
        def count(_):
            self.live["c"] = replace(self.live["c"], revision="new")
            return 350

        with self.assertRaisesRegex(ValueError, "snapshot drift"):
            firsthand_plan(
                "How much did I pay for the chair?",
                self.date,
                self.native,
                self.live,
                lambda *args: str(args),
                count,
                personal=True,
            )

    def test_cannot_merge_two_floors_for_one_source(self):
        self.native = (self.a, self.a, self.b)
        with self.assertRaisesRegex(ValueError, "duplicate native"):
            self.plan(personal=True)

    def test_reject_stale_coordinates_and_replacement_of_a_fit(self):
        from experiments.public_longmemeval.v8_firsthand_score import MODES, inspect

        row = {m: dict(coords=[["a", 1, 3, 4]], tokens=256, fit=True) for m in MODES}
        self.assertEqual(inspect(row)[0], (256, {"a"}, set()))
        row["personal"]["coords"][0][2] = 5
        with self.assertRaisesRegex(ValueError, "interval"):
            inspect(row)
        row["personal"]["coords"][0][2] = 4
        with self.assertRaisesRegex(ValueError, "feasible"):
            inspect(row)
        row["personal"]["tokens"] = 257
        with self.assertRaisesRegex(ValueError, "budget"):
            inspect(row)

    def test_rebudget_keeps_original_ordinals_and_counts_exact_chat(self):
        from experiments.public_longmemeval.v8_firsthand_probe import preserve_intervals
        from experiments.public_longmemeval.v8_locked_refill import Plan

        query = dict(question="How much did I pay?", question_date=self.date)
        before = Plan("fit", 240, (self.a, self.c), "original")
        swap = Plan("fit", 221, (self.a, self.b), "swap")
        append = Plan("fit", 256, (self.a, self.c, self.b), "append")

        def protect(candidate, cost):
            return preserve_intervals(
                query, self.live, before, candidate, lambda *args: json.dumps(args), lambda _: cost
            )

        self.assertEqual(protect(swap, 230).refs, before.refs)
        self.assertIn("except tax", protect(swap, 230).prompt)
        self.assertEqual(protect(swap, 257), before)
        self.assertEqual(protect(append, 222), append)

    def test_independent_score_rejects_changed_original_ordinal(self):
        from experiments.public_longmemeval.v8_firsthand_score import MODES, inspect

        modes = (*MODES, "guarded")
        row = {m: dict(coords=[["a", 0, 3, 4]], tokens=256, fit=True) for m in modes}
        row["guarded"]["coords"][0][1] = 1
        with self.assertRaisesRegex(ValueError, "moved"):
            inspect(row, modes)

    def test_four_way_probe_rejects_unpinned_coordinates_before_selection(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from experiments.public_longmemeval.v8_guarded_replay import verify_controls
        from experiments.public_longmemeval.v8_locked_score import POOL

        with TemporaryDirectory() as root:
            path = Path(root) / "control.json"
            path.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "control drift"):
                verify_controls(path, [], POOL)
