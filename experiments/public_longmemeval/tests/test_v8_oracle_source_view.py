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


class FeasibleSourceViewTests(unittest.TestCase):
    def test_exact_prefilter_includes_gap_and_role(self):
        text = "user: " + ("Long words " * 12) + ". Tiny fact."
        options = v.units(text)
        packets, scans, feasible = v.feasible_packets(text, options, len)
        self.assertEqual(scans, 3)
        self.assertEqual(feasible, 1)
        self.assertEqual(packets[0][2], "user: [...] Tiny fact.")
        self.assertLessEqual(len(packets[0][2]), v.VIEW_TOKENS)

    def test_no_feasible_packet_no_writer_call(self):
        text = "user: " + ("Long words " * 12) + "."
        spans, view, r = v.make_feasible_view(text, "2026-01-01", len,
                                               lambda _: self.fail("writer called"))
        self.assertEqual((spans, view, r["status"]), ([], None, "no_feasible_view"))
        self.assertEqual((r["scans"], r["feasible"], r["calls"]), (1, 0, 0))

    def test_writer_gets_only_prevalidated_packets(self):
        import json
        text = "user: " + ("Long words " * 12) + ". Tiny fact."
        def choose(prompt):
            payload = json.loads(prompt.split("<|im_start|>user\n")[1].split("<|im_end|>")[0])
            self.assertEqual(set(payload), {"role", "date", "source", "views"})
            self.assertEqual(payload["source"], text)
            self.assertEqual(payload["views"], [[1, "user: [...] Tiny fact."]])
            return "1", len(prompt), 1
        spans, view, r = v.make_feasible_view(text, "2026-01-01", len, choose)
        self.assertEqual(r["status"], "selected")
        self.assertEqual(text[slice(*spans[0])], "Tiny fact.")
        self.assertEqual(view, "user: [...] Tiny fact.")
        self.assertEqual((r["calls"], r["offered"]), (1, 1))

    def test_reject_invalid_or_abstained_packet_id(self):
        text = "user: " + ("Long words " * 12) + ". Tiny fact."
        for raw, expected in (("2", "invalid"), ("1,2", "invalid"), ("0", "writer_abstained"), ("01", "invalid")):
            spans, view, r = v.make_feasible_view(text, "2026-01-01", len,
                                                  lambda prompt: (raw, len(prompt), 1))
            self.assertEqual((spans, view, r["status"]), ([], None, expected))

    def test_bounded_enumeration_and_offers(self):
        text = "user: " + " ".join("X." for _ in range(24))
        packets, scans, feasible = v.feasible_packets(text, v.units(text), len)
        self.assertEqual(scans, v.MAX_SCANS)
        self.assertGreater(feasible, 0)
        self.assertLessEqual(len(packets), v.MAX_PACKETS)
        self.assertTrue(all(0 < len(x[2]) <= v.VIEW_TOKENS for x in packets))

    def test_overbudget_writer_no_call(self):
        text = "user: " + ("Long words " * 12) + ". Tiny fact."
        def count(s):
            return v.PLAN_INPUT + 1 if s.startswith("<|im_start|>") else len(s)
        _, view, r = v.make_feasible_view(text, "2026-01-01", count,
                                          lambda _: self.fail("writer called"))
        self.assertIsNone(view)
        self.assertEqual(r["status"], "writer_over_budget")
        self.assertEqual(r["calls"], 0)
