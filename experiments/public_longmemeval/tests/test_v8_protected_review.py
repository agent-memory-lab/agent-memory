"""R12-R2 relation and partial-review contracts, no model invocation."""
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest.mock import patch

from experiments.public_longmemeval import v8_active_qa as qa
from experiments.public_longmemeval import v8_premise_shadow as shadow
from experiments.public_longmemeval import v8_protected_exchange as exchange
from experiments.public_longmemeval import v8_protected_review as review


class TestProtectedReview(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="case", question="Compare Alice and Bob",
                      question_date="2024-06-02T00:00:00+00:00")
        self.pool = {k: SimpleNamespace(source_id=k, occurred_at="2024-05-01",
                                       text=t) for k,t in (
            ("a","Alice has blue"),("b","unrelated "*20),
            ("c","Bob has red"),("d","Bob no longer has red"))}
        self.ranked = tuple(self.pool)
        self.plan = shadow.plan(self.q["question"],self.q["question_date"],
            lambda _: [dict(id="p1",subject="Alice",attribute="color",qualifiers="-"),
                       dict(id="p2",subject="Bob",attribute="color",qualifiers="-")])
        self.count = len
        self.limit = len(qa.prompt(qa.ANSWER,self.q,[self.pool[k] for k in ("a","b")]))
        self.req = exchange.prepare(self.q,self.pool,self.ranked,self.count,self.limit,self.plan)

    def test_partial_review_never_removes_unreviewed_original(self):
        subset = dict(self.req,sources=[self.req["sources"][0],self.req["sources"][2]])
        report = review.decode(subset,"1:SI\n2:IS")
        out = exchange.exchange(self.q,self.pool,self.ranked,self.count,self.limit,
                               self.plan,self.req,report,reviewed_ids=("a","c"))
        self.assertIn("b",out["protected"])
        self.assertEqual(out["packet"],("a","b"))
        self.assertEqual(out["reviewed_sources"],2)
        self.assertEqual(out["unreviewed_sources"],2)
        self.assertFalse(out["delivery_authorized"])

    def test_subset_digest_and_order_are_bound(self):
        sub = dict(self.req,sources=self.req["sources"][:2])
        report = review.decode(sub,"1:SI\n2:II")
        for ids in (("b","a"),("a","c"),("a","a"),()):
            with self.assertRaises(ValueError):
                exchange.exchange(self.q,self.pool,self.ranked,self.count,self.limit,
                                  self.plan,self.req,report,reviewed_ids=ids)

    def test_compact_decoder_rejects_partial_or_wrong_identity(self):
        sub = dict(self.req,sources=self.req["sources"][:2])
        for raw in ("1:SI","2:SI\n1:II","1:SI\n2:IZ","1:SI\n2:I","INVALID"):
            with self.assertRaises(ValueError):
                review.decode(sub,raw)
        result = review.decode(sub,"1:SU\n2:IC")
        self.assertEqual(result["premises"][1]["relations"][1]["relation"],"counter")
        self.assertEqual(result["premises"][0]["relations"][0]["quote"],self.pool["a"].text)

    def test_budgeted_prefix_keeps_whole_text_and_actual_template(self):
        first = dict(self.req,sources=self.req["sources"][:1])
        cap = len(review.render(first))
        with patch.object(review,"REVIEW_LIMIT",cap):
            sub,p,n = review.bounded(self.req,len)
        self.assertEqual(sub,first)
        self.assertEqual(n,len(p))
        self.assertIn(self.pool["a"].text,p)
        with patch.object(review,"REVIEW_LIMIT",cap-1):
            self.assertIsNone(review.bounded(self.req,len))

    def test_model_invalid_or_no_plan_falls_back_and_counts(self):
        physical = Counter()
        def fake(p):
            n = len(p)
            physical.update(calls=1,input=n,output=3)
            return "INVALID",n,3
        with patch.object(review,"ANSWER_LIMIT",self.limit), patch.object(review,"REVIEW_LIMIT",10000):
            result = review.propose(self.q,self.pool,self.ranked,len,self.plan,fake,physical)
            self.assertEqual(result["packet"],result["control"])
            self.assertEqual(result["review_status"],"invalid")
            self.assertEqual(result["classified_sources"],0)
            self.assertEqual(physical["calls"],1)
            no_plan = review.propose(self.q,self.pool,self.ranked,len,None,fake,physical)
            self.assertEqual(no_plan["review_status"],"no_plan")
            self.assertEqual(physical["calls"],1)

    def test_actual_callback_path_freezes_before_answer_and_dedup(self):
        physical = Counter()
        events = []
        def plan_case(q,c,p):
            return None,dict(calls=0,input=0,output=0,ms=0,status="invalid")
        def predict(p):
            events.append("answer")
            physical.update(calls=1,input=len(p),output=3)
            return "1: blue",len(p),3
        with patch.object(review,"ANSWER_LIMIT",self.limit), \
             patch.object(review.capture,"plan_case",side_effect=plan_case), \
             patch.object(qa,"projection",return_value=self.pool), \
             patch.object(qa,"bm25",return_value=self.ranked), \
             patch.object(review.replay,"freeze",return_value={"synthetic":True}):
            row = review.capture_case(self.q,{"case_id":"case"},len,predict,physical,
                       lambda _:events.append("plan"),lambda _:events.append("packet"))
        self.assertEqual(events,["plan","packet","answer"])
        self.assertEqual(row["physical"]["calls"],1)
        self.assertEqual(row["arms"]["control"],row["arms"]["protected"])
        self.assertFalse(row["delivery_authorized"])
