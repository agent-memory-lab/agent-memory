from collections import Counter
from copy import deepcopy
import unittest
from experiments.public_longmemeval import v8_source_support_batch as batch
from experiments.public_longmemeval import v8_source_support_probe as support


def sample():
    rows, requests = [], {}
    for i in range(25):
        key = "case-"+str(i)
        def add(axis,payload):
            k = batch.request_id(key,axis,payload)
            requests[k] = dict(case_id=key,axis=axis,payload=payload)
            return k
        full = add(support.AXIS,dict(question="What color?",answer="blue",evidence=["blue","correction teal"]))
        cited = add(support.AXIS,dict(question="What color?",answer="blue",evidence=["blue"]))
        official = add("official",["single-session-user","What color?","teal","blue",False,None])
        a = dict(proposal_status="hypothesis",requests=dict(full=full,cited=cited,correctness=official))
        rows.append(dict(case_id=key,abstain=False,arms=dict(control=a,guided=deepcopy(a))))
    return dict(schema="v8-support-judge-batch/1",shard=0,cohort_sha="cohort",prediction_sha="prediction",
                reader_usage={},rows=rows,requests=requests)


class TestBatch(unittest.TestCase):
    def test_support_conflict_and_correctness_distinct(self):
        value = sample()
        use = Counter()
        def classify(payload,axis):
            use.update(calls=1,input=12,output=2)
            return (axis == "official" or len(payload["evidence"])==1),"valid"
        rows, result = batch.evaluate(value,classify,use)
        self.assertEqual(use["calls"],75)
        self.assertEqual(result["arms"]["guided"]["strict_yes"],25)
        self.assertEqual(result["arms"]["guided"]["supported_correct"],0)
        self.assertEqual(result["arms"]["control"]["support_conflict"],25)
        self.assertNotIn("blue",str(rows))
        self.assertFalse(result["formal_gate"])

    def test_mismatched_axis_and_content_rejected_before_calls(self):
        value = sample()
        a = value["rows"][0]["arms"]["control"]
        a["requests"]["full"] = a["requests"]["correctness"]
        with self.assertRaises(ValueError):
            batch.evaluate(value,lambda *_: self.fail("called"),Counter())
        value = sample()
        k = next(iter(value["requests"]))
        value["requests"][k]["payload"]["answer"]="changed"
        with self.assertRaises(ValueError):
            batch.validate(value)

    def test_blocked_not_supported(self):
        def blocked(*_):
            raise ValueError("calibration allowance exceeded")
        rows,result = batch.evaluate(sample(),blocked,Counter())
        self.assertEqual(result["judge_usage"]["calls"],0)
        self.assertEqual(result["arms"]["control"]["unresolved"],25)
        self.assertEqual(result["arms"]["control"]["supported_correct"],0)
