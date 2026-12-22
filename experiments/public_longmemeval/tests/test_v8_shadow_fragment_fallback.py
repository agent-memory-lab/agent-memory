from types import SimpleNamespace
from unittest import TestCase
from experiments.public_longmemeval.v8_shadow_fragment_fallback import intervals,select_spans


class ShadowFragmentTests(TestCase):
    def source(self,text,date="2026-01-01"):
        return SimpleNamespace(text=text,occurred_at=date)

    def test_intervals_original_nonempty(self):
        text="user: First sentence. Second sentence!\nThird sentence."
        spans=intervals(text)
        self.assertIn("Second sentence!",[text[a:b] for a,b in spans])
        self.assertIn("Second sentence!\nThird sentence.",[text[a:b] for a,b in spans])
        self.assertTrue(all(0<=a<b<=len(text) for a,b in spans))

    def test_recover_short_span_with_budget(self):
        source={"a":self.source("user: "+"Noise "*80+". The blue bicycle arrived.")}
        render=lambda s:"".join(source[k].text[a:b] for k,a,b in s)
        spans,prompt,scans=select_spans("What color bicycle arrived?",["a"],source,render,len)
        self.assertEqual(prompt,"The blue bicycle arrived.")
        self.assertLessEqual(len(prompt),256)
        self.assertLessEqual(scans,128)

    def test_distinct_source_and_marginal_coverage(self):
        source={"a":self.source("user: Museum tour.", "2026-01-02"),
                "b":self.source("user: Garden project.", "2026-01-01")}
        render=lambda s:" ".join(source[k].text[a:b] for k,a,b in s)
        spans,prompt,_=select_spans("museum garden",["a","b"],source,render,len)
        self.assertEqual([x[0] for x in spans],["b","a"])

    def test_no_truncation_or_overbudget_send(self):
        source={"a":self.source("user: bicycle "+"very "*200)}
        render=lambda s:"".join(source[k].text[a:b] for k,a,b in s)
        spans,prompt,_=select_spans("bicycle",["a"],source,render,len)
        self.assertEqual((spans,prompt),([],None))

    def test_pool_and_tokenizer_validation(self):
        s={"a":self.source("user: museum")}
        with self.assertRaises(ValueError):
            select_spans("museum",["a","a"],s,lambda _: "x",len)
        with self.assertRaises(ValueError):
            select_spans("museum",["a"],s,lambda _: "x",lambda _:0)
