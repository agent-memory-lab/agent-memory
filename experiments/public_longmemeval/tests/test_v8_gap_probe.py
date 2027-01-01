"""Pre-lock proposals cannot stand in for authorization or semantic QA."""

import json
import unittest

from experiments.public_longmemeval.public_retrieval import BlindSession
from experiments.public_longmemeval.v8_firsthand_score import MODES, inspect
from experiments.public_longmemeval.v8_gap_probe import _plans, _scope, propose


def render(q, date, evidence):
    return json.dumps([q, date, evidence])


class GapProbeTests(unittest.TestCase):
    date = "2025-01-02T10:20:00+00:00"
    failed = dict(coords=[], fit=False, tokens=400)

    def plans(self, texts, anchors, *, budget=256, n=1, scope="personal", date=None, audit=None):
        live = {
            f"s.t{i:04d}": BlindSession(f"s.t{i:04d}", date or self.date, t)
            for i, t in enumerate(texts)
        }
        return _plans(
            "Which game did I finish first?",
            self.date,
            scope,
            set(anchors),
            list(live)[:n],
            live,
            self.failed,
            render,
            lambda wire: budget,
            audit=audit,
        )

    def test_opt_in_only_and_no_new_evidence_on_admitted_or_missing(self):
        for base in (
            self.failed,
            dict(coords=[], tokens=None, fit=False),
            dict(coords=[["a", 0, 8, 8]], tokens=256, fit=True),
        ):
            for result in propose(
                {}, {}, [], base, render, len, exploratory=base != self.failed
            ).values():
                self.assertEqual(result, base)
        self.assertIsNone(_scope("How many times did I go to Denver?"))
        self.assertIsNone(_scope("What did we do after the visit?"))

    def test_two_dated_observations_and_strict_budget(self):
        texts = [
            "user: I finished the first game last week.",
            "user: I finished the second game yesterday.",
        ]
        anchors = ("finish", "game", "first", "second")
        result = self.plans(texts, anchors)
        self.assertEqual(len(result["scope"]["coords"]), 1)
        self.assertEqual(len(result["wave"]["coords"]), 2)
        self.assertEqual(self.plans(texts, anchors, budget=257)["wave"], self.failed)

    def test_explicit_changes_retained_or_block_personal_scope(self):
        texts = [
            "user: I finished the game yesterday.",
            "user: Correction, game finished last week.",
        ]
        anchors = ("game", "finish")
        result = self.plans(texts, anchors, n=2)
        self.assertIn("s.t0001", [c[0] for c in result["wave"]["coords"]])
        texts[1] = "assistant: Correction, game finished last week."
        self.assertEqual(self.plans(texts, anchors, n=2)["wave"], self.failed)

    def test_future_rejected_and_nonhuman_ineligible(self):
        with self.assertRaisesRegex(ValueError, "future"):
            self.plans(["user: game"], ["game"], date="2026-01-01T00:00:00+00:00")
        with self.assertRaisesRegex(ValueError, "role"):
            self.plans(["tool: game"], ["game"])

    def test_decision_needs_adjacent_user_confirmation(self):
        texts = ["assistant: Name options include Sparrow or Owl.", "user: Sparrow is perfect!"]
        result = self.plans(texts, ["name"], scope="decision")
        self.assertEqual(result["scope"], self.failed)
        self.assertEqual(len(result["wave"]["coords"]), 2)
        texts[1] = "user: What is a Sparrow?"
        self.assertEqual(self.plans(texts, ["name"], scope="decision")["wave"], self.failed)

    def test_group_reuses_dates_and_appends_only_to_existing_ordinals(self):
        texts = [
            "user: Prefer sailing and boating courses in Seattle.",
            "user: I'd like sailing and boating classes.",
            "user: Recommend a course in Seattle.",
        ]
        result = self.plans(texts, ["sail", "boat", "recommend"], scope="preference", n=3)
        self.assertEqual(len(result["packed"]["coords"]), 3)
        self.assertEqual(result["wave"]["coords"], result["packed"]["coords"][:2])
        modes = (*MODES, "guarded", "scope", "wave", "packed")
        row = dict.fromkeys(modes, self.failed)
        row.update(result)
        inspect(row, modes)
        row["packed"]["coords"].reverse()
        with self.assertRaisesRegex(ValueError, "moved wave"):
            inspect(row, modes)

    def test_sentence_is_never_a_whole_turn_or_a_cut_exception(self):
        sentence = "An engine test took 45 seconds."
        for prefix in ("Introduction. ", "Exception. "):
            text = "assistant: " + prefix + sentence + " The setup details follow."
            key = "s.t0000"
            result = _plans(
                "Report the engine test duration",
                self.date,
                "document",
                {"engin", "test"},
                [key],
                {key: BlindSession(key, self.date, text)},
                self.failed,
                render,
                lambda wire: 300 if "setup" in wire else 240,
            )
            if prefix.startswith("Exception"):
                self.assertEqual(result["scope"], self.failed)
            else:
                _, a, b, n = result["scope"]["coords"][0]
                self.assertEqual(text[a:b], sentence)
                self.assertLess(b, n)


    def test_audit_distinguishes_budget_and_required_role_conflict(self):
        texts = ["user: I finished the game yesterday."]
        anchors = ("game", "finish")
        audit = {}
        original = self.plans(texts, anchors, budget=257)
        self.assertEqual(self.plans(texts, anchors, budget=257, audit=audit), original)
        self.assertEqual(audit["scope"]["reason"], "budget_blocked")
        self.assertGreater(audit["scope"]["budget_rejections"], 0)
        self.assertEqual(audit["wave"], audit["scope"])
        texts.append("assistant: Correction, game finished last week.")
        audit = {}
        result = self.plans(texts, anchors, n=2, audit=audit)
        self.assertEqual(result["wave"], self.failed)
        self.assertEqual(audit["wave"]["reason"], "required_role_or_scope_conflict")
        self.assertEqual(audit["wave"]["attempts"], 0)
        self.assertEqual(audit["wave"]["required"], 1)

    def test_audit_does_not_restore_pre_wave_plan_after_new_obligation(self):
        texts = [
            "user: I finished the first game yesterday.",
            "user: Correction, I finished the first game last week.",
        ]
        live = {
            f"s.t{i:04d}": BlindSession(f"s.t{i:04d}", self.date, t)
            for i, t in enumerate(texts)
        }
        audit = {}
        result = _plans(
            "Which game did I finish first?", self.date, "personal",
            {"game", "finish", "first"}, list(live)[:1], live, self.failed,
            render, lambda wire: 257 if "Correction" in wire else 240, audit=audit,
        )
        self.assertTrue(result["scope"]["fit"])
        self.assertEqual(result["wave"], self.failed)
        self.assertEqual(audit["scope"]["reason"], "fit")
        self.assertEqual(audit["wave"]["reason"], "budget_blocked")
        self.assertGreater(audit["wave"]["required"], audit["scope"]["required"])

    def test_lossless_wave_keeps_new_correction_and_historical_control(self):
        texts = [
            "user: I finished the first game yesterday.",
            "user: Correction, I finished the first game last week.",
        ]
        live = {
            f"s.t{i:04d}": BlindSession(f"s.t{i:04d}", self.date, t)
            for i, t in enumerate(texts)
        }

        def meter(wire):
            rows = json.loads(wire)[2]
            if "Correction" not in wire:
                return 240
            if len(rows) == 1 and isinstance(rows[0][0], str):
                self.assertEqual([r[0] for r in rows[0][1]], [1, 2])
                return 256
            return 257

        args = (
            "Which game did I finish first?", self.date, "personal",
            {"game", "finish", "first"}, list(live)[:1], live,
            self.failed, render, meter,
        )
        old = _plans(*args)
        new = _plans(*args, grouped_render=render)
        self.assertEqual({k: new[k] for k in old}, old)
        self.assertFalse(old["wave"]["fit"])
        self.assertEqual(new["lossless_wave"]["tokens"], 256)
        self.assertEqual([c[0] for c in new["lossless_wave"]["coords"]], list(live))
        modes = (*MODES, "guarded", "scope", "wave", "packed", "lossless_wave")
        row = dict.fromkeys(modes, self.failed)
        row.update(new)
        inspect(row, modes)
        row["wave"] = old["scope"]
        row["packed"] = row["wave"]
        with self.assertRaisesRegex(ValueError, "replaced"):
            inspect(row, modes)

    def test_lossless_wave_does_not_merge_different_times(self):
        from experiments.public_longmemeval.v8_gap_probe import _grouped_rows

        rows = [
            [1, "2025-01-02T10:20:00Z", "user: one"],
            [2, "2025-01-02T10:21:00Z", "assistant", "two"],
            [3, "2025-01-02T10:20:00Z", "user: three"],
        ]
        self.assertEqual(len(_grouped_rows(rows)), 3)
        rows[1][1] = rows[0][1]
        grouped = _grouped_rows(rows)
        self.assertEqual(grouped, [[rows[0][1], [[1, "user: one"],
                                                [2, "assistant", "two"],
                                                [3, "user: three"]]]])
