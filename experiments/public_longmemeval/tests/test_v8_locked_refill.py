"""Meter all trials as complete prompts. No model, predictions or gold required."""
import json
import unittest
from dataclasses import replace
from datetime import datetime

from experiments.public_longmemeval.v8_fragment_packet import Fragment, Source
from experiments.public_longmemeval.v8_locked_refill import locked_refill


class LockedRefill(unittest.TestCase):
    def setUp(self):
        self.date = "2026-08-03T08:09:00+00:00"
        self.live = {
            "a": Source("A", self.date, "user", "user: Atlas room changed."),
            "b": Source("B", self.date, "assistant", "assistant: Except Friday."),
            "c": Source("C", self.date, "user", "user: The Atlas fee is 14."),
        }
        self.refs = (Fragment("b", "B", 11, 25), Fragment("a", "A", 0, 25))

    def plan(self, cost, **options):
        def render(q, date, rows):
            return json.dumps([q, date, rows])
        return locked_refill("Atlas room and fee?", self.date, self.refs, self.live,
                             render, lambda wire: cost(json.loads(wire)), **options)

    def test_no_sacrifice_and_no_silent_truncation(self):
        denied = self.plan(lambda p: 257 if len(p[2]) > 1 else 95)
        self.assertEqual((denied.status, denied.prompt, denied.refs), ("over_budget", None, ()))
        accepted = self.plan(lambda p: 256 if len(p[2]) == 2 else 257)
        self.assertEqual(accepted.refs, self.refs)
        self.assertEqual(accepted.tokens, 256)
        self.assertEqual(json.loads(accepted.prompt)[2][0][2:], ["assistant", "Except Friday."])

    def test_only_append_whole_turn_after_original_ordinals(self):
        result = self.plan(lambda p: 200 + 16 * len(p[2]))
        self.assertEqual(result.refs, self.refs + (Fragment("c", "C", 0, 26),))
        self.assertEqual([row[0] for row in json.loads(result.prompt)[2]], [1, 2, 3])
        self.assertEqual(self.plan(lambda p: 200, refill=False).refs, self.refs)

    def test_time_round_trip_and_role(self):
        later = "2026-08-03T09:09:00.000321+02:00"
        self.live["b"] = replace(self.live["b"], date=later)
        plan = self.plan(lambda p: 242 if "-" not in p[1] else 257, refill=False)
        _, when, rows = json.loads(plan.prompt)
        self.assertEqual(datetime.fromisoformat(when).isoformat(), self.date)
        self.assertEqual(rows[0][1], later)
        self.assertEqual(rows[0][2], "assistant")
        self.assertEqual(datetime.fromisoformat(rows[1][1]).isoformat(), self.date)

    def test_reject_changed_binding_invalid_meter_and_duplicate(self):
        with self.assertRaises(ValueError):
            self.plan(lambda p: True)
        with self.assertRaises(ValueError):
            self.plan(lambda p: 256, cap=257)
        original = self.refs
        self.refs = self.refs + (self.refs[0],)
        with self.assertRaises(ValueError):
            self.plan(lambda p: 90)
        self.refs = original
        self.live["b"] = replace(self.live["b"], revision="updated")
        with self.assertRaises(ValueError):
            self.plan(lambda p: 85)

    def test_no_optional_unrelated_turn(self):
        self.live["c"] = replace(self.live["c"], text="user: Ferry tomorrow.")
        self.assertEqual(self.plan(lambda p: 50).refs, self.refs)

    def test_inventory_change_at_final_metering(self):
        def measure(payload):
            self.live["a"] = replace(self.live["a"], revision="new")
            return 150
        with self.assertRaisesRegex(ValueError, "drift"):
            self.plan(measure)

    def test_blocked_attempt_needs_all_changes_and_bound_revisions(self):
        from types import SimpleNamespace
        from experiments.public_longmemeval.v8_locked_refill import observed_refs

        query = {"question": "Atlas room?"}
        rows = [dict(id=r.source, start=r.start, end=r.end, revision=r.revision,
                     text=self.live[r.source].text[r.start:r.end]) for r in self.refs]
        attempts = {json.dumps({**query, "evidence": rows}): 322}
        packet = SimpleNamespace(citations=())
        trace = dict(mandatory_status="over_budget", mandatory_tokens=322,
                     mandatory_ids=["a", "b"], update_ids=["b"])
        self.assertEqual(observed_refs(query, self.live, packet, trace, attempts), self.refs)
        for change in (dict(update_ids=["c"]), dict(mandatory_ids=["a", "b", "c"])):
            with self.assertRaises(ValueError):
                observed_refs(query, self.live, packet, {**trace, **change}, attempts)
        self.live["a"] = replace(self.live["a"], revision="other")
        with self.assertRaisesRegex(ValueError, "revision"):
            observed_refs(query, self.live, packet, trace, attempts)

    def test_only_new_anchors_can_consume_spare_budget_when_requested(self):
        self.live["c"] = replace(self.live["c"], text="user: Atlas room.")
        self.assertEqual(len(self.plan(lambda p: 235).refs), 3)
        self.assertEqual(self.plan(lambda p: 235, novel_only=True).refs, self.refs)
        self.live["c"] = replace(self.live["c"], text="user: Atlas fee.")
        self.assertEqual(len(self.plan(lambda p: 235, novel_only=True).refs), 3)

    def test_selected_cannot_lose_its_anchor_or_shrink_a_required_interval(self):
        from types import SimpleNamespace
        from experiments.public_longmemeval.v8_locked_refill import observed_refs

        query = {"question": "Atlas room?"}

        def packet(refs, n):
            rows = [dict(id=r.source, start=r.start, end=r.end, revision=r.revision,
                         text=self.live[r.source].text[r.start:r.end]) for r in refs]
            citations = tuple(SimpleNamespace(source_id=r.source, revision=r.revision, span=r)
                              for r in refs)
            return SimpleNamespace(citations=citations, input_tokens=n,
                                   prompt=json.dumps({**query, "evidence": rows}))

        required = packet(self.refs, 200)
        trace = dict(mandatory_status="covered", mandatory_tokens=200,
                     mandatory_ids=["a", "b"], update_ids=["b"])
        # A token-count tie must not make a different packet interchangeable.
        missing = packet(self.refs[:1], 200)
        attempts = {required.prompt: 200, missing.prompt: 200}
        with self.assertRaisesRegex(ValueError, "missing mandatory attempt"):
            observed_refs(query, self.live, missing, trace, attempts)
        with self.assertRaisesRegex(ValueError, "missing mandatory source"):
            observed_refs(query, self.live, missing, trace, attempts, mandatory_raw=required.prompt)
        expanded = (replace(self.refs[0], start=0), self.refs[1])
        selected = packet(expanded, 205)
        attempts = {required.prompt: 200, selected.prompt: 205}
        self.assertEqual(observed_refs(query, self.live, selected, trace, attempts,
                                       mandatory_raw=required.prompt), expanded)
        shrunk = packet((self.refs[0], replace(self.refs[1], end=16)), 189)
        with self.assertRaisesRegex(ValueError, "interval"):
            observed_refs(query, self.live, shrunk, trace,
                          {required.prompt: 200, shrunk.prompt: 189}, mandatory_raw=required.prompt)

    def test_text_cost_diagnosis_cannot_authorize_a_shortened_packet(self):
        seen = []

        def text_cost(value):
            seen.append(value)
            return 7

        denied = self.plan(lambda p: 257, count_text=text_cost)
        self.assertEqual(seen, ["Except Friday.\nuser: Atlas room changed."])
        self.assertEqual((denied.tokens, denied.blocked_text_tokens), (257, 7))
        self.assertEqual((denied.status, denied.prompt, denied.refs), ("over_budget", None, ()))
        with self.assertRaises(ValueError):
            self.plan(lambda p: 257, count_text=lambda text: True)
        accepted = self.plan(lambda p: 256, count_text=text_cost)
        self.assertIsNone(accepted.blocked_text_tokens)
        self.assertEqual(len(seen), 1)
