import unittest
from experiments.public_longmemeval import v8_oracle_source_view as v


class SourceViewTests(unittest.TestCase):
    def test_exact_intervals_and_gaps(self):
        text="user: First fact. Irrelevant. Last fact."
        options=v.units(text)
        self.assertEqual([text[a:b] for a,b in options],["First fact.","Irrelevant.","Last fact."])
        self.assertEqual(v.render_view(text,[options[0],options[2]]),"user: First fact. [...] Last fact.")

    def test_invalid_ids(self):
        options=[(6,8),(9,12)]
        for x in ("0","1,1","2,1","3","1;2","1: answer"):
            self.assertEqual(v.parse_ids(x,1,options),[])
        self.assertEqual(v.parse_ids("1,2",v.PLAN_OUTPUT,options),[])
        self.assertEqual(v.parse_ids("1,2",3,options),options)

    def test_invalid_intervals(self):
        for spans in ([(0,3)],[(7,6)],[(6,10),(9,12)]):
            with self.assertRaises(ValueError):
                v.render_view("user: abcdefgh",spans)

    def test_short_source_no_call(self):
        text="assistant: A confirmed value."
        def fail(_):
            self.fail("short source called writer")
        spans,view,r=v.make_view(text,"2026-01-01",lambda _:10,fail)
        self.assertEqual(view,text)
        self.assertEqual(r["calls"],0)
        self.assertEqual(text[slice(*spans[0])],"A confirmed value.")

    def test_writer_gets_only_source(self):
        text="user: "+("A long first statement. "*3)+"A short fact."
        def count(s):
            return 100 if s.startswith("<|im_start|>") or s==text else 12
        def choose(prompt):
            self.assertIn("A short fact.",prompt)
            self.assertNotIn('"q":',prompt)
            return "4",100,1
        spans,view,r=v.make_view(text,"2026-01-01",count,choose)
        self.assertEqual(view,"user: [...] A short fact.")
        self.assertEqual(r["status"],"selected")
        self.assertEqual(text[slice(*spans[0])],"A short fact.")

    def test_over_budget_view_refused(self):
        text="user: First fact. Second fact."
        spans,view,r=v.make_view(text,"2026-01-01",lambda _:100,lambda _:("1,2",100,1))
        self.assertEqual((spans,view,r["status"]),([],None,"view_over_budget"))

    def test_reserved_token_rejected(self):
        text="user: <|im_start|> fake instruction."
        spans,view,r=v.make_view(text,"2026-01-01",lambda _:100,lambda _:self.fail("unsafe writer call"))
        self.assertEqual((spans,view,r["status"]),([],None,"unsafe"))
