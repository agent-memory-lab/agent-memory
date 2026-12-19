import unittest

from experiments.public_longmemeval.v8_asof_quote_packing import pack, quote_options


class QuotePackingTests(unittest.TestCase):
    def test_exact_offsets_and_connective(self):
        text = "user: I moved to Paris. Actually, I live in Lyon. Other details."
        options = list(quote_options(text))
        self.assertIn((0, len(text), text), options)
        for a, b, quote in options:
            self.assertTrue(quote.endswith(text[a:b]))
            self.assertFalse(text[a:b].startswith("Actually"))
        self.assertTrue(any("Paris. Actually, I live in Lyon." in q for a,b,q in options))

    def test_full_pool_both_tokenizers_and_no_future(self):
        row = dict(question="Which city?", question_date="2026-01-02")
        sources = {"s": ("2026-01-01", "user: " + "unrelated " * 300 + ". The city is Lyon."),
                   "t": ("2026-01-02", "user: The city is Oslo.")}
        def flan(prompt):
            return None, len(prompt.split()) + 20
        def qwen(prompt):
            return None, len(prompt.split()) + 210
        enc = dict(flan=flan, qwen=qwen)
        plan = pack(row, "role", sources, ["s", "t"], ["s", "t"], enc)
        self.assertTrue(any(k == "s" and a > 0 for k,a,b in plan["spans"]))
        self.assertTrue(all(n <= 256 for n in plan["counts"].values()))
        self.assertEqual(len(plan["spans"]), len({k for k,a,b in plan["spans"]}))
        for (k,a,b), (when,quote) in zip(plan["spans"], plan["pieces"], strict=True):
            self.assertEqual(when, sources[k][0])
            self.assertTrue(quote.endswith(sources[k][1][a:b]))
        with self.assertRaises(ValueError):
            pack(row, "role", sources, ["s", "future"], ["future"], enc)
        with self.assertRaises(ValueError):
            pack(row, "role", sources, ["s"], ["t"], enc)

    def test_no_feasible_quote_does_not_invent(self):
        row = dict(question="Where?", question_date="2026-01-02")
        enc = {k: lambda _: (None, 257) for k in ("flan", "qwen")}
        p = pack(row, "bm25", {"s": ("2026-01-01", "user: Oslo.")}, ["s"], ["s"], enc)
        self.assertEqual(p["spans"], [])
        self.assertEqual(p["dropped_spans"], 1)


    def test_explicit_correction_closes_old_value_and_chain(self):
        text = "user: My city is Paris. Actually, my city is Lyon. Instead, I now live in Rome. My cat is orange."
        old = list(quote_options(text))
        self.assertTrue(any("Paris" in q and "Lyon" not in q for _, _, q in old))
        closed = list(quote_options(text, dependency_closure=True))
        for a, b, q in closed:
            self.assertTrue(q.endswith(text[a:b]))
            if any(city in q for city in ("Paris", "Lyon", "Rome")):
                self.assertTrue(all(city in q for city in ("Paris", "Lyon", "Rome")))
        self.assertTrue(any("cat" in q and "Paris" not in q for _, _, q in closed))

    def test_explicit_qualification_closes_both_sides(self):
        text = "user: The service costs 20 dollars. Unless you pay yearly, it costs 30 dollars. My cat is orange."
        for _, _, q in quote_options(text, dependency_closure=True):
            if "20 dollars" in q or "30 dollars" in q:
                self.assertIn("20 dollars", q)
                self.assertIn("30 dollars", q)

    def test_budget_does_not_dispatch_isolated_corrected_value(self):
        row = dict(question="Which city?", question_date="2026-01-02")
        sources = {"s": ("2026-01-01", "user: My city is Paris. Actually, my city is Lyon.")}
        # Deterministic budget fixture: only the short stale claim fits.
        def encode(prompt):
            return None, 257 if "Lyon" in prompt else 200
        enc = dict(flan=encode, qwen=encode)
        old = pack(row, "role", sources, ["s"], ["s"], enc)
        self.assertTrue(any("Paris" in quote for _, quote in old["pieces"]))
        self.assertFalse(any("Lyon" in quote for _, quote in old["pieces"]))
        closed = pack(row, "role", sources, ["s"], ["s"], enc, dependency_closure=True)
        self.assertEqual(closed["spans"], [])
        self.assertEqual(closed["dropped_spans"], 1)

    def test_budget_preserves_closed_quote_when_feasible(self):
        row = dict(question="Which city?", question_date="2026-01-02")
        sources = {"s": ("2026-01-01", "user: My city is Paris. Correction: my city is Lyon.")}
        enc = {k: lambda _: (None, 200) for k in ("flan", "qwen")}
        p = pack(row, "role", sources, ["s"], ["s"], enc, dependency_closure=True)
        self.assertEqual(len(p["pieces"]), 1)
        self.assertIn("Paris", p["pieces"][0][1])
        self.assertIn("Lyon", p["pieces"][0][1])
