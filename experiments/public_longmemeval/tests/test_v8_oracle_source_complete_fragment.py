import unittest
from types import SimpleNamespace
from experiments.public_longmemeval import v8_oracle_source_complete_fragment as exp


class SourceCompleteFragmentTests(unittest.TestCase):
    def setUp(self):
        self.src={
            "a":SimpleNamespace(text="user: Project started Monday. Irrelevant chatter.",occurred_at="1"),
            "b":SimpleNamespace(text="user: Project ended Friday. Other details.",occurred_at="2"),
        }
        self.render=lambda spans: " ".join(self.src[k].text[a:b] for k,a,b in spans)

    def test_keeps_both_sources_with_repeated_terms(self):
        spans,prompt,_=exp.select("project start and end",["b","a"],self.src,self.render,len)
        self.assertEqual([x[0] for x in spans],["a","b"])
        self.assertEqual(prompt,self.render(spans))

    def test_no_partial_packet_if_joint_budget_impossible(self):
        spans,prompt,_=exp.select("project",["a","b"],self.src,self.render,lambda p: 257)
        self.assertEqual(spans,[])
        self.assertIsNone(prompt)

    def test_short_alternative_respects_exact_count(self):
        spans,prompt,_=exp.select("project",["a","b"],self.src,self.render,
                                 lambda p: 200 if len(p)<60 else 257)
        self.assertEqual(len(spans),2)
        self.assertLess(len(prompt),60)

    def test_duplicate_or_unknown_sources_rejected(self):
        for ids in (["a","a"],["a","missing"]):
            with self.assertRaises(ValueError):
                exp.select("project",ids,self.src,self.render,len)

    def test_reserved_control_rejected_without_partial_delivery(self):
        def render(spans):
            raise ValueError("reserved control token in prompt")
        self.assertEqual(exp.select("project",["a","b"],self.src,render,len)[:2],([],None))
