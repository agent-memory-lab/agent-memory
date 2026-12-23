import unittest
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from types import SimpleNamespace
from experiments.public_longmemeval import v8_temporal_hint_qa as temporal
from experiments.public_longmemeval.v8_temporal_hint_qa import evidence, prompts, plan_pair, project

class TemporalHintTests(unittest.TestCase):
    def setUp(self):
        self.text = "user: I finished yesterday. I start tomorrow."
        self.source = {"s":SimpleNamespace(text=self.text,occurred_at="2026-12-23T09:00:00+08:00")}
        self.q = {"question":"When?", "question_date":"2026-12-24"}
        self.spans = [["s",0,len(self.text)]]

    def test_exact_source_retained_and_conditional_metadata(self):
        original,_ = evidence(self.spans,self.source)
        hinted,n = evidence(self.spans,self.source,True)
        self.assertEqual(hinted[0][:3],original[0])
        self.assertEqual(n,2)
        self.assertEqual(hinted[0][3]["if_session_day_is_reference"],
                         [["yesterday","2026-12-22"],["tomorrow","2026-12-24"]])

    def test_fragment_does_not_add_hidden_hints(self):
        end=self.text.index(" I start")
        hinted,n=evidence([["s",0,end]],self.source,True)
        self.assertEqual(n,1)
        self.assertEqual(hinted[0][3]["if_session_day_is_reference"][0][0],"yesterday")

    def test_partial_phrase_not_extracted(self):
        end=self.text.index("yesterday")+3
        hinted,n=evidence([["s",0,end]],self.source,True)
        self.assertEqual(n,0)
        self.assertEqual(len(hinted[0]),3)

    def test_budget_fallback_never_crops(self):
        base,new,mode,n=prompts(self.q,self.spans,self.source,
                                lambda q,d,e:repr(e),
                                lambda s:257 if "if_session_day" in s else 200)
        self.assertEqual(mode,"hint_over_budget")
        self.assertIsNone(new)
        self.assertIn(self.text,base)
        self.assertEqual(n,2)

    def test_no_hint_no_second_model_call(self):
        end=self.text.index("yesterday")
        _,new,mode,n=prompts(self.q,[["s",0,end]],self.source,
                             lambda q,d,e:repr(e),lambda s:100)
        self.assertEqual((new,mode,n),(None,"no_visible_hint",0))

    def test_duplicate_source_rejected(self):
        with self.assertRaises(ValueError):
            evidence(self.spans*2,self.source,True)

    def test_overflow_uses_real_fragment_selector_with_question_text(self):
        # Exercise the actual selection path that failed in the cloud run.
        raw = "user: I finished yesterday. " + "unrelated " * 100 + "."
        source = {"s":SimpleNamespace(text=raw,occurred_at=self.source["s"].occurred_at)}
        render = lambda q,d,e:repr(e)
        qa = SimpleNamespace(render=render)
        with patch.object(temporal.frag, "reader_dependencies", return_value=(qa,None,None)):
            spans,base,new,mode,n = plan_pair(
                {"question":"When did I finish yesterday?", "question_date":"2026-12-24"},
                source,["s"],render,len)
        self.assertEqual(len(spans),1)
        self.assertLess(spans[0][2],len(raw))
        self.assertLessEqual(len(base),256)
        self.assertEqual(mode,"paired")
        self.assertEqual(n,1)
        self.assertIn("yesterday",base)
        self.assertIn("2026-12-22",new)

    def test_projection_skips_non_development_metadata(self):
        # A non-dev row lacks category deliberately: it must never be inspected.
        key = "case-" + temporal.stable("dev")[:24]
        with TemporaryDirectory() as d:
            data = Path(d)/"data.json"
            data.write_text(json.dumps([{"question_id":"holdout"},
                {"question_id":"dev","question_type":"temporal-reasoning"}]))
            qa = SimpleNamespace(inputs=lambda _: ({}, []))
            with patch.object(temporal.hist,"project",return_value={"pins":{},"gold":{key:["s"]}}), patch.object(temporal,"N",1), patch.object(temporal,"reader_dependencies",return_value=(qa,None,None)), patch.object(temporal,"source_preflight",return_value=[]):
                self.assertEqual(project(None,data)["gold"],{key:["s"]})

    def test_causal_missing_source_is_not_silently_removed(self):
        self.assertEqual(temporal.source_membership(["a","b"],{"a":1},{"a":1,"b":2}),["b"])
        with self.assertRaisesRegex(ValueError,"label identity"):
            temporal.source_membership(["a","bad"],{"a":1},{"a":1,"b":2})
        with self.assertRaisesRegex(ValueError,"label identity"):
            temporal.source_membership(["a","a"],{"a":1},{"a":1})

    def test_blocked_case_cannot_dispatch(self):
        receipt = dict(calls=0,input=0,output=0,answer="",cited=[],status="source_not_visible",ms=0)
        row = dict(case_id="dev",intervention="source_not_visible",spans=[],hints=0,original=receipt,conditional=dict(receipt))
        with patch.object(temporal,"N",1):
            temporal.validate([row],{})
            row["original"] = dict(receipt,calls=1,input=1)
            with self.assertRaisesRegex(ValueError,"blocked case dispatched"):
                temporal.validate([row],{"calls":1,"input":1})

if __name__=="__main__":
    unittest.main()
