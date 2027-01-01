"""Sparse authorized source snapshots, using original coordinates."""
import json
from types import SimpleNamespace as NS
from unittest import TestCase

from experiments.public_longmemeval.v8_compact_selection import select_compact
from experiments.public_longmemeval.v8_fragment_packet import (
    Fragment, Source, WindowedSource, build_packet, resolve_citations,
)


class WindowedFragmentPacket(TestCase):
    def setUp(self):
        self.rev = "a" * 64
        self.offset = 10_000_000
        self.size = self.offset + 3
        self.old = Fragment("a", self.rev, 2, 5)
        self.new = Fragment("a", self.rev, self.offset, self.size)
        self.live = {"a": self.source(((2, "旧日期"), (self.offset, "新日期")))}

    def source(self, windows, *, revision=None, date="2026-06-01", role="user"):
        return WindowedSource(revision or self.rev, date, role, self.size, windows)

    def packet(self, refs=None, *, live=None):
        refs = (self.old, self.new) if refs is None else refs
        return build_packet("When?", "2026-07-01", refs, refs,
                            self.live if live is None else live, len)

    def test_large_sparse_coordinates_without_gap_allocation(self):
        packet = self.packet()
        self.assertEqual(packet.status, "covered")
        self.assertEqual(sum(len(s) for _, s in self.live["a"].windows), 6)
        self.assertEqual(json.loads(packet.prompt)["e"][0][2], [[1, "旧日期"], [2, "新日期"]])
        self.assertEqual(resolve_citations(packet, (2,), self.live), (self.new,))

    def test_gap_cannot_be_fabricated_as_one_citation(self):
        with self.assertRaisesRegex(ValueError, "outside authorized windows"):
            self.packet((Fragment("a", self.rev, 2, self.size),))

    def test_adjacent_and_overlapping_windows_preserve_coordinates(self):
        live = {"a": self.source(((4, "期新"), (2, "旧日期"), (6, "值")))}
        ref = Fragment("a", self.rev, 2, 7)
        self.assertEqual(json.loads(self.packet((ref,), live=live).prompt)["e"][0][2],
                         [[1, "旧日期新值"]])

    def test_conflicting_or_malformed_windows_fail_closed(self):
        for windows in (((2, "abc"), (3, "X")), ((True, "x"),),
                        ((self.size, "x"),), ((2, ""),), ((2, b"x"),),
                        ((2, "x"), (3, "y")) * 129):
            with self.subTest(windows=windows), self.assertRaises(ValueError):
                self.source(windows)

    def test_refresh_rechecks_all_delivered_fragments(self):
        packet = self.packet()
        cases = (self.source(((2, "旧日期"),)),
                 self.source(((2, "旧日期"), (self.offset, "假日期"))),
                 self.source(self.live["a"].windows, revision="b" * 64),
                 self.source(self.live["a"].windows, role="assistant"),
                 WindowedSource(self.rev, "2026-06-01", "user", self.size + 1,
                                self.live["a"].windows))
        for src in cases:
            with self.subTest(src=src), self.assertRaises(ValueError):
                resolve_citations(packet, (1,), {"a": src})

    def test_compact_selector_checks_full_source_size_and_sparse_text(self):
        rows = [dict(id="a", revision=self.rev, start=ref.start, end=ref.end, text=text)
                for ref, text in ((self.old, "旧日期"), (self.new, "新日期"))]
        def select(*a, **kw):
            raw = json.dumps(dict(question="When?", evidence=rows))
            n = kw["count_input"](raw)
            return NS(status="covered", prompt=raw, input_tokens=n,
                      citations=tuple(NS(source_id="a", revision=self.rev, source_chars=self.size,
                                         span=NS(start=r["start"], end=r["end"])) for r in rows))
        def run():
            return select_compact(select, None, "When?", "2026-07-01", (), self.live, len)
        self.assertEqual(run().status, "covered")
        rows[1]["text"] = "错误值"
        with self.assertRaisesRegex(ValueError, "source mismatch"):
            run()
        rows[1]["text"] = "新日期"
        self.size -= 1
        with self.assertRaisesRegex(ValueError, "citation drift"):
            run()

    def test_full_source_compatibility(self):
        live = {"a": Source(self.rev, "2026-06-01", "user", "xx旧日期")}
        self.assertEqual(self.packet((self.old,), live=live).status, "covered")
