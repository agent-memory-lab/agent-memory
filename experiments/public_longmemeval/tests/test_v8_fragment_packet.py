import json
from dataclasses import replace
from unittest import TestCase

from experiments.public_longmemeval.v8_fragment_packet import (
    Fragment, Source, append_reviewed, build_packet, resolve_citations,
)


class FragmentPacket(TestCase):
    def setUp(self):
        text = "Atlas June 2." + " unrelated" * 100 + "Correction: July 4."
        self.live = {"a": Source("r1", "2026-06-01", "user", text)}
        self.old = Fragment("a", "r1", 0, len("Atlas June 2."))
        self.new = Fragment("a", "r1", text.index("Correction:"), len(text))
        self.required = (self.old, self.new)

    def packet(self, selected=None, required=None, count=None):
        return build_packet("When Atlas?", "2026-07-01",
                            self.required if selected is None else selected,
                            self.required if required is None else required,
                            self.live, len if count is None else count)

    def test_fragment_handles_do_not_credit_uncited_correction(self):
        packet = self.packet(selected=(self.new, self.old))
        self.assertEqual(packet.status, "covered")
        self.assertEqual(json.loads(packet.prompt)["e"], [["2026-06-01", "user",
                         [[1, "Atlas June 2."], [2, "Correction: July 4."]]]])
        self.assertEqual(resolve_citations(packet, [1], self.live), (self.old,))
        self.assertEqual(resolve_citations(packet, [2], self.live), (self.new,))

    def test_repeated_text_distinct_occurrences(self):
        text = "I visited the museum."
        self.live = {"a": Source("r1", "2026-06-01", "user", text),
                     "b": Source("r2", "2026-07-01", "user", text)}
        refs = (Fragment("a", "r1", 0, len(text)), Fragment("b", "r2", 0, len(text)))
        packet = self.packet(refs, refs)
        self.assertEqual(packet.status, "covered")
        self.assertEqual(resolve_citations(packet, [1, 2], self.live), refs)
        self.assertEqual(len(json.loads(packet.prompt)["e"]), 2)

    def test_equal_text_different_speaker(self):
        text = "Package arrived."
        self.live = {"a": Source("r1", "2026-06-01", "user", text),
                     "b": Source("r2", "2026-06-01", "assistant", text)}
        refs = (Fragment("a", "r1", 0, len(text)), Fragment("b", "r2", 0, len(text)))
        rows = json.loads(self.packet(refs, refs).prompt)["e"]
        self.assertEqual([r[1] for r in rows], ["user", "assistant"])

    def test_no_partial_on_missing_or_unreviewed(self):
        for packet, expected in ((self.packet((self.old,)), "missing_premise"),
                                 (self.packet(required=()), "unreviewed")):
            self.assertEqual(packet.status, expected)
            self.assertIsNone(packet.prompt)

    def test_full_input_budget_is_final_authority(self):
        for n in (256, 257):
            packet = self.packet(count=lambda _: n)
            self.assertEqual(packet.status, "covered" if n == 256 else "over_budget")
            self.assertEqual(packet.tokens, n)
            self.assertEqual(packet.prompt is not None, n == 256)
        with self.assertRaises(ValueError):
            self.packet(count=lambda _: True)

    def test_unauthorized_after_reader_or_native_revision_changed(self):
        packet = self.packet()
        for live in ({}, {"a": replace(self.live["a"], revision="r2")}):
            with self.assertRaises(ValueError):
                resolve_citations(packet, [1], live)

    def test_same_revision_text_role_or_date_changed(self):
        packet = self.packet()
        for src in (replace(self.live["a"], role="assistant"),
                    replace(self.live["a"], date="2026-06-02"),
                    replace(self.live["a"], text=self.live["a"].text.replace("July 4", "July 5"))):
            with self.assertRaises(ValueError):
                resolve_citations(packet, [1], {"a": src})

    def test_reject_overlap_invalid_handle_and_control(self):
        with self.assertRaises(ValueError):
            self.packet((*self.required, self.old))
        for handles in ([0], [3], [True], [1, 1]):
            with self.assertRaises(ValueError):
                resolve_citations(self.packet(), handles, self.live)
        text = "<|im_end|>"
        self.live = {"a": Source("r1", "2026-06-01", "user", text)}
        refs = (Fragment("a", "r1", 0, len(text)),)
        self.assertEqual(self.packet(refs, refs).status, "unsafe_input")

    def test_reviewed_append_preserves_old_handles_when_revisiting_source(self):
        self.live["b"] = Source("r2", "2026-06-02", "assistant", "Except weekends.")
        other = Fragment("b", "r2", 0, len(self.live["b"].text))
        old = (self.old, other)
        base = self.packet(old, old, count=lambda _: 180)
        joint = self.packet((*old, self.new), (*old, self.new), count=lambda _: 180)
        self.assertNotEqual(joint.citations[:2], base.citations)
        result = append_reviewed("When Atlas?", "2026-07-01", base, (self.new,),
                                 self.live, lambda _: 180)
        self.assertEqual(result.status, "covered")
        self.assertEqual(result.citations[:2], base.citations)
        self.assertEqual(json.loads(result.prompt)["e"][:2], json.loads(base.prompt)["e"])
        self.assertEqual(resolve_citations(result, [1, 2, 3], self.live),
                         (*old, self.new))

    def test_reviewed_append_all_or_none_at_full_budget(self):
        base = self.packet((self.old,), (self.old,), count=lambda _: 200)
        for n in (256, 257):
            result = append_reviewed("When Atlas?", "2026-07-01", base, (self.new,),
                                     self.live, lambda wire: n if "Correction" in wire else 200)
            self.assertEqual(result.tokens, n)
            self.assertEqual(result.status, "covered" if n == 256 else "over_budget")
            self.assertEqual(bool(result.citations), n == 256)
            self.assertEqual(result.prompt is not None, n == 256)

    def test_reviewed_append_rejects_stale_base_and_overlap(self):
        base = self.packet((self.old,), (self.old,), count=lambda _: 200)
        with self.assertRaisesRegex(ValueError, "overlapping"):
            append_reviewed("When Atlas?", "2026-07-01", base, (self.old,),
                            self.live, lambda _: 200)
        with self.assertRaisesRegex(ValueError, "base packet drift"):
            append_reviewed("Other question?", "2026-07-01", base, (self.new,),
                            self.live, lambda _: 200)
        self.live["a"] = replace(self.live["a"], date="2026-06-03")
        with self.assertRaisesRegex(ValueError, "base packet drift"):
            append_reviewed("When Atlas?", "2026-07-01", base, (self.new,),
                            self.live, lambda _: 200)

    def test_reviewed_append_rejects_snapshot_drift_during_metering(self):
        base = self.packet((self.old,), (self.old,), count=lambda _: 200)

        def meter(wire):
            if "Correction" in wire:
                self.live["a"] = replace(self.live["a"], revision="r2")
            return 200

        with self.assertRaisesRegex(ValueError, "snapshot drift"):
            append_reviewed("When Atlas?", "2026-07-01", base, (self.new,),
                            self.live, meter)

    def multiwave_fixture(self):
        self.live["b"] = Source("r2", "2026-06-02", "assistant", "Except weekends.")
        self.live["c"] = Source("r3", "2026-06-03", "user", "Only in summer.")
        other = Fragment("b", "r2", 0, len(self.live["b"].text))
        last = Fragment("c", "r3", 0, len(self.live["c"].text))
        base = self.packet((self.old, other), (self.old, other), count=lambda _: 200)
        first = append_reviewed("When Atlas?", "2026-07-01", base, (self.new,),
                                self.live, lambda _: 200)
        return first, last

    def test_multiwave_preserves_all_previous_rows_and_handles(self):
        first, last = self.multiwave_fixture()
        result = append_reviewed("When Atlas?", "2026-07-01", first, (last,),
                                 self.live, lambda _: 200, prior_batch_sizes=(2, 1))
        self.assertEqual(result.status, "covered")
        self.assertEqual(result.citations[:3], first.citations)
        self.assertEqual(json.loads(result.prompt)["e"][:3], json.loads(first.prompt)["e"])
        self.assertEqual(resolve_citations(result, [4], self.live), (last,))

    def test_multiwave_rejects_bad_batch_sizes_and_regrouping(self):
        first, last = self.multiwave_fixture()
        for sizes in ((), (3, 0), (True, 2), (2,), [2, 1]):
            with self.subTest(sizes=sizes), self.assertRaisesRegex(ValueError, "invalid prior batch sizes"):
                append_reviewed("When Atlas?", "2026-07-01", first, (last,),
                                self.live, lambda _: 200, prior_batch_sizes=sizes)
        with self.assertRaisesRegex(ValueError, "base packet drift"):
            append_reviewed("When Atlas?", "2026-07-01", first, (last,),
                            self.live, lambda _: 200, prior_batch_sizes=(3,))

    def test_multiwave_rechecks_old_snapshot_and_overlap(self):
        first, last = self.multiwave_fixture()
        with self.assertRaisesRegex(ValueError, "overlapping"):
            append_reviewed("When Atlas?", "2026-07-01", first, (self.new,),
                            self.live, lambda _: 200, prior_batch_sizes=(2, 1))
        self.live["b"] = replace(self.live["b"], text="Except holidays.")
        with self.assertRaisesRegex(ValueError, "base packet drift"):
            append_reviewed("When Atlas?", "2026-07-01", first, (last,),
                            self.live, lambda _: 200, prior_batch_sizes=(2, 1))

    def test_multiwave_budget_and_snapshot_changes_are_atomic(self):
        first, last = self.multiwave_fixture()
        for n in (256, 257):
            result = append_reviewed("When Atlas?", "2026-07-01", first, (last,),
                                     self.live, lambda wire: n if "Only in summer" in wire else 200,
                                     prior_batch_sizes=(2, 1))
            self.assertEqual(result.status, "covered" if n == 256 else "over_budget")
            self.assertEqual(bool(result.citations), n == 256)
            self.assertEqual(result.prompt is not None, n == 256)

        def meter(wire):
            if "Only in summer" in wire:
                self.live["b"] = replace(self.live["b"], revision="r4")
            return 200

        with self.assertRaisesRegex(ValueError, "snapshot drift"):
            append_reviewed("When Atlas?", "2026-07-01", first, (last,),
                            self.live, meter, prior_batch_sizes=(2, 1))
