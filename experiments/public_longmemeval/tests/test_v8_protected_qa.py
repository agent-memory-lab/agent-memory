"""R12-R3 actual callback replay and private seal contracts."""
from collections import Counter
from copy import deepcopy
import json
import unittest

from experiments.public_longmemeval import v8_premise_selection as selection
from experiments.public_longmemeval import v8_protected_review as review
from experiments.public_longmemeval import v8_protected_qa as runner
from experiments.public_longmemeval import v8_source_support_probe as support


class TestProtectedQA(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="case", question="What color did I choose?",
                      question_date="2024-06-02T00:00:00+00:00")
        self.rec = dict(case_id="case",sessions=[
            dict(source_id="s1",occurred_at="2024-05-01T00:00:00+00:00",
                 turns=[dict(role="user",content="I chose blue."),
                        dict(role="user",content="Correction: I chose teal.")]),
            dict(source_id="s2",occurred_at="2024-07-01T00:00:00+00:00",
                 turns=[dict(role="user",content="I chose amber.")])])
        self.used = Counter()
        self.events = []

    def count(self,p):
        return len(p)//3+1

    def predict(self,p):
        if selection.COMPACT_PLAN in p:
            self.events.append("plan_call")
            raw = "I|chosen color"
        elif review.RULE in p:
            self.events.append("review_call")
            self.assertIn("plan",self.events)
            body = json.loads(p.split("<|im_start|>user\n")[1].split("<|im_end|>")[0])
            raw = "\n".join(f"{i}:S" for i,_ in enumerate(body["evidence"],1))
        else:
            self.events.append("answer_call")
            self.assertIn("packet",self.events)
            raw = "1: teal"
        n = self.count(p)
        self.used.update(calls=1,input=n,output=4)
        return raw,n,4

    def collect(self,reverse=False):
        row = review.capture_case(self.q,self.rec,self.count,self.predict,self.used,
               lambda v:self.events.append("plan"),lambda v:self.events.append("packet"),
               reverse=reverse)
        return json.loads(support.canonical(row))

    def test_exact_replay_and_identical_packet_reuse(self):
        row = self.collect(reverse=True)
        self.assertEqual(self.events,["plan_call","plan","review_call","packet","answer_call"])
        self.assertEqual(row["decision"]["review_status"],"valid")
        self.assertEqual(row["physical"]["calls"],3)
        self.assertEqual(runner.replay_case(self.q,self.rec,row,self.count,reverse=True),row["physical"])
        self.assertNotIn("amber",str(row))
        self.assertEqual(len(runner.events(row)),2)

    def test_mutated_raw_and_budget_receipts_rejected(self):
        row = self.collect()
        for change in ("raw","receipt","source","answer"):
            bad = deepcopy(row)
            if change=="raw":
                bad["decision"]["review_raw"]="INVALID"
            elif change=="receipt":
                bad["decision"]["receipt"]["input"]+=1
            elif change=="source":
                bad["ranked"].reverse()
            else:
                bad["arms"]["control"]["sealed"]["raw"]="1: fake"
            with self.assertRaises(ValueError):
                runner.replay_case(self.q,self.rec,bad,self.count)

    def test_over_budget_never_dispatches(self):
        row = review.capture_case(self.q,self.rec,lambda _:513,
                lambda _:self.fail("called"),self.used,lambda _:None,lambda _:None)
        row = json.loads(support.canonical(row))
        self.assertEqual(row["physical"],dict(calls=0,input=0,output=0))
        self.assertEqual(runner.replay_case(self.q,self.rec,row,lambda _:513),row["physical"])
