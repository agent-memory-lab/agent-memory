import unittest

from experiments.public_longmemeval.v8_asof_reader_capacity import (
    frozen_arms, literal, observe, paired, reference_literal, render,
    reuse_observation, select_shared,
)


class AsOfReaderCapacityTests(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="c", question="Where?", question_date="2026-01-02T00:00:00+00:00")
        self.c = dict(case_id="c", sessions=[
            dict(source_id="s", occurred_at="2026-01-02T00:00:00+00:00",
                 turns=[dict(role="user", content="Oslo")]),
            dict(source_id="f", occurred_at="2026-01-03T00:00:00+00:00",
                 turns=[dict(role="user", content="Bergen")]),
        ])
        self.span = [["s.t0000", 0, 10]]
        row = dict(ranking=["s.t0000"], pool=["s.t0000"],
                   plans={"256": dict(spans=self.span)},
                   results={"256": dict(sent=self.span, calls=1, input=120)})
        self.old = dict(case_id="c", excluded=["f.t0000"], arms={"role": row, "bm25": row})

    def test_equal_cutoff_and_future_excluded(self):
        row = frozen_arms(self.q, self.c, self.old)
        self.assertIn("Oslo", render(row, "role"))
        self.assertNotIn("Bergen", render(row, "role"))
        self.assertNotIn("Oslo", render(row, "empty"))
        self.assertEqual(render(row, "role"), render(row, "bm25"))

    def test_invalid_span_and_future_rank_fail_closed(self):
        for replacement in ([["s.t0000", 0, 100]], [["f.t0000", 0, 2]]):
            self.old["arms"]["role"]["plans"]["256"]["spans"] = replacement
            self.old["arms"]["role"]["results"]["256"]["sent"] = replacement
            with self.assertRaises(ValueError):
                frozen_arms(self.q, self.c, self.old)
        self.old["arms"]["role"]["ranking"].append("f.t0000")
        with self.assertRaises(ValueError):
            frozen_arms(self.q, self.c, self.old)

    def test_count_full_model_template_and_never_truncate(self):
        calls = []
        def generate(x):
            calls.append(x)
            return "ABSTAIN", 2
        for n in (256, 257):
            r = observe("prompt", lambda _: ("ids", n), generate)
            self.assertEqual(r["calls"], int(n == 256))
            self.assertEqual(r["required"], n)
        self.assertEqual(calls, ["ids"])
        self.assertEqual(observe(None, None, None)["status"], "no_plan")

    def test_reference_literal_numeric_and_text_denominators(self):
        for value, expected in ((3, "3"), (0, "0"), (-2, "-2"), (2.5, "2.5")):
            with self.subTest(value=value):
                self.assertEqual(reference_literal(value), (literal(expected), "numeric"))
        self.assertEqual(reference_literal(" THREE  Tickets "), (literal("three tickets"), "text"))
        self.assertNotEqual(reference_literal(3)[0], literal("three"))
        self.assertEqual(reference_literal(" "), (None, "text"))
        for value in (True, False, None, [], {}, float("inf"), float("nan")):
            with self.subTest(value=value):
                self.assertEqual(reference_literal(value), (None, "unsupported"))

    def test_pairing_not_independent_means(self):
        self.assertEqual(paired([1, 0, -1])["delta"], 0)
        self.assertEqual(paired([1, 0, -1])["gained"], 1)
        self.assertIsNone(paired([])["ci95"])


    def test_shared_whole_spans_and_both_template_limits(self):
        row = frozen_arms(self.q, self.c, self.old)
        row["arms"]["role"] = dict(spans=[["s.t0000", 0, 10], ["s.t0001", 0, 4]],
                                   pieces=[["t", "Oslo"], ["t", "Bergen"]])
        def encoder(offset):
            return lambda prompt: (None, offset + 70*("Oslo" in prompt) + 60*("Bergen" in prompt))
        plan = select_shared(row, "role", {"flan": encoder(100), "qwen": encoder(186)})
        self.assertEqual(plan["spans"], [row["arms"]["role"]["spans"][0]])
        self.assertEqual(plan["pieces"], [["t", "Oslo"]])
        self.assertEqual(plan["counts"]["qwen"], 256)
        self.assertEqual(plan["dropped_spans"], 1)
        plan = select_shared(row, "role", {"flan": encoder(100), "qwen": encoder(197)})
        self.assertEqual(plan["spans"], [])
        self.assertEqual(plan["dropped_spans"], 2)

    def test_shared_skips_oversize_first_without_truncating_second(self):
        row = frozen_arms(self.q, self.c, self.old)
        row["arms"]["role"] = dict(spans=[["s.t0000", 0, 10], ["s.t0001", 0, 4]],
                                   pieces=[["t", "Oslo"], ["t", "Bergen"]])
        def encode(prompt):
            return None, 100 + 180*("Oslo" in prompt) + 40*("Bergen" in prompt)
        plan = select_shared(row, "role", {"flan": encode, "qwen": encode})
        self.assertEqual(plan["pieces"], [["t", "Bergen"]])
        self.assertEqual(plan["spans"], [["s.t0001", 0, 4]])
        self.assertEqual(plan["dropped_spans"], 1)

    def test_reuse_requires_identical_prompt_and_receipt(self):
        row = frozen_arms(self.q, self.c, self.old)
        prior = dict(calls=1, input=100, required=100, output=2, spans=self.span)
        self.assertEqual(reuse_observation(row, row, "role", prior,
                                           lambda _: (None, 100))["reused"], 1)
        self.assertIsNone(reuse_observation(row, dict(row, question="When?"), "role", prior,
                                           lambda _: (None, 100)))
        with self.assertRaises(ValueError):
            reuse_observation(row, row, "role", prior, lambda _: (None, 101))

    def test_explicit_512_diagnostic_does_not_change_default_cap(self):
        row = frozen_arms(self.q, self.c, self.old)
        encoders = {name: (lambda _: (None, 400)) for name in ("flan", "qwen")}
        self.assertEqual(select_shared(row, "role", encoders)["spans"], [])
        self.assertEqual(select_shared(row, "role", encoders, 512)["spans"], self.span)
        self.assertEqual(observe("p", encoders["flan"], lambda _: ("x", 1))["calls"], 0)
        self.assertEqual(observe("p", encoders["flan"], lambda _: ("x", 1), 512)["calls"], 1)
        with self.assertRaises(ValueError):
            select_shared(row, "role", encoders, 513)
