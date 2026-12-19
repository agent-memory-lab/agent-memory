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
