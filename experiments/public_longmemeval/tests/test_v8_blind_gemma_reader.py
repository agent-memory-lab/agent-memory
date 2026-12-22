from unittest import TestCase
from experiments.public_longmemeval.v8_blind_gemma_reader import citation_grammar, read_case, validate


class BlindGemmaReaderTests(TestCase):
    def read(self, n=256, out=7, inp=None, spans=1, prompt="p"):
        def predict(p, cap):
            self.assertEqual((p, cap), ("p", 256))
            return "1: answer", n if inp is None else inp, out
        return read_case(prompt, spans, lambda _: n, predict,
                         lambda text, count: ("hypothesis", "answer", [1]),
                         blocked="over_budget")

    def test_exact_cap(self):
        r = self.read()
        self.assertEqual((r["input"], r["calls"], r["answer"], r["cited"]),
                         (256, 1, "answer", 1))

    def test_over_budget_never_calls(self):
        r = read_case("p", 1, lambda _: 257, None, None, blocked="ready")
        self.assertEqual((r["calls"], r["input"], r["status"]),
                         (0, 0, "alternate_over_budget"))

    def test_frozen_empty_never_calls(self):
        r = read_case(None, 0, None, None, None, blocked="over_budget")
        self.assertFalse(r["baseline_ready"])
        self.assertEqual((r["calls"], r["answer"]), (0, ""))

    def test_missing_spans_refuses(self):
        with self.assertRaisesRegex(ValueError, "without frozen evidence"):
            self.read(spans=0)

    def test_truncation_not_accepted(self):
        r = self.read(out=48)
        self.assertEqual((r["status"], r["answer"], r["cited"]), ("limit", "", 0))

    def test_bad_receipt(self):
        with self.assertRaisesRegex(ValueError, "receipt drift"):
            self.read(inp=255)

    def test_meter_and_cohort(self):
        rows = [dict(case_id=str(i), **(self.read() if i < 20 else
                read_case(None, 0, None, None, None, blocked="over_budget")))
                for i in range(50)]
        validate(rows, dict(calls=20, input=5120, output=140))
        with self.assertRaisesRegex(ValueError, "meter drift"):
            validate(rows, dict(calls=19, input=5120, output=140))
        with self.assertRaisesRegex(ValueError, "cohort drift"):
            validate(rows[:-1], dict(calls=20, input=5120, output=140))

    def test_grammar_bounds_and_abstention(self):
        for count in range(1, 9):
            grammar = citation_grammar(count)
            self.assertIn('"ABSTAIN"', grammar)
            self.assertEqual(grammar.splitlines()[2],
                             'ref ::= ' + ' | '.join(f'"{i}"' for i in range(1, count+1)))

    def test_grammar_rejects_bad_scope(self):
        for count in (0, 9, True, 1.0, None):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "invalid citation scope"):
                citation_grammar(count)

    def test_original_parser_still_rejects_duplicate_or_outside_refs(self):
        from experiments.public_longmemeval.v8_native_e5_causal_qa import parse
        for output in ("1,1: Friday", "2: Friday", "1: ABSTAIN", "Friday"):
            with self.subTest(output=output):
                row = read_case("p", 1, lambda _: 256, lambda p,b: (output,256,7),
                                parse, blocked="over_budget")
                self.assertEqual((row["status"],row["answer"],row["cited"]),("invalid","",0))

    def test_original_parser_keeps_abstention_and_valid_citation(self):
        from experiments.public_longmemeval.v8_native_e5_causal_qa import parse
        for output,expected in (("ABSTAIN",("abstain","",0)),
                                ("2,1: Friday",("hypothesis","Friday",2))):
            row = read_case("p", 2, lambda _: 256, lambda p,b: (output,256,7),
                            parse, blocked="over_budget")
            self.assertEqual((row["status"],row["answer"],row["cited"]),expected)
