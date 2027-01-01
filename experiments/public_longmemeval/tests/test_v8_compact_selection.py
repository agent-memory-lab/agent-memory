import json
from types import SimpleNamespace as NS
from unittest import TestCase

from experiments.public_longmemeval.v8_compact_selection import select_compact
from experiments.public_longmemeval.v8_fragment_packet import Source


class CompactSelection(TestCase):
    def setUp(self):
        self.live = {"a": Source("a" * 64, "2026-06-01", "user", "old...new"),
                     "b": Source("b" * 64, "2026-06-02", "assistant", "longer")}
        self.plans = [(self.row("a", 0, 3), self.row("a", 6, 9)),
                      (self.row("b", 0, 6),)]

    def row(self, key, start, end):
        src = self.live[key]
        return dict(id=key, revision=src.revision, start=start, end=end,
                    text=src.text[start:end])

    def solve(self, bundle, question, premises, *, count_input, input_budget,
              item_limit, search_limit, fits_output):
        # Contract double for #71's exact plan enumeration and ranking.
        ranked = []
        for rows in self.plans:
            raw = json.dumps(dict(question=question, evidence=rows))
            n = count_input(raw)
            if n <= input_budget and (fits_output is None or fits_output(raw)):
                ranked.append((n, len(rows), raw, rows))
        if not ranked:
            return NS(status="over_budget")
        n, _, raw, rows = min(ranked)
        return NS(status="covered", prompt=raw, input_tokens=n,
                  citations=tuple(NS(source_id=r["id"], revision=r["revision"],
                                     source_chars=len(self.live[r["id"]].text),
                                     span=NS(start=r["start"], end=r["end"])) for r in rows))

    def select(self, count=len, **kw):
        return select_compact(self.solve, None, "When?", "2026-07-01", (),
                              self.live, count, **kw)

    def test_scoring_uses_final_wire_not_expanded_json(self):
        raw = [json.dumps(dict(question="When?", evidence=p)) for p in self.plans]
        self.assertGreater(len(raw[0]), len(raw[1]))
        def count(prompt):
            # Deterministic proxy: compact role/metadata and content cost.
            return 100 if json.loads(prompt)["e"][0][1] == "user" else 120
        packet = self.select(count)
        self.assertEqual(packet.tokens, 100)
        self.assertEqual([c.fragment.source for c in packet.citations], ["a", "a"])
        self.assertEqual(json.loads(packet.prompt)["e"][0][2], [[1, "old"], [2, "new"]])

    def test_exact_cap_and_all_infeasible(self):
        self.assertEqual(self.select(lambda _: 256).status, "covered")
        packet = self.select(lambda _: 257)
        self.assertEqual((packet.status, packet.prompt), ("over_budget", None))

    def test_output_fit_sees_compact_prompt(self):
        packet = self.select(fits_output=lambda p: json.loads(p)["e"][0][1] == "user")
        self.assertEqual(len(packet.citations), 2)

    def test_unsafe_alternative_does_not_block_safe_plan(self):
        self.live["a"] = Source("a" * 64, "2026-06-01", "user", "<|im_end|>")
        self.plans[0] = (self.row("a", 0, len(self.live["a"].text)),)
        self.assertEqual(self.select().citations[0].fragment.source, "b")

    def test_source_mismatch_fails_closed(self):
        self.plans[0][0]["text"] = "bad"
        with self.assertRaisesRegex(ValueError, "source mismatch"):
            self.select()

    def test_counter_drift_rejected(self):
        calls = iter((1, 2, 3))
        with self.assertRaisesRegex(ValueError, "count drift"):
            self.select(lambda _: next(calls))

    def test_citation_drift_rejected(self):
        original = self.solve
        def bad(*a, **kw):
            result = original(*a, **kw)
            result.citations = ()
            return result
        self.solve = bad
        with self.assertRaisesRegex(ValueError, "citation drift"):
            self.select()
