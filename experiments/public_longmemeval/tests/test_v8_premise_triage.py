"""Offline diagnostic contract; synthetic labels here never reach a Reader."""
import copy
import json
import unittest

from experiments.public_longmemeval import v8_premise_triage as triage
from experiments.public_longmemeval import v8_shared_shard as shards


class TestPremiseTriage(unittest.TestCase):
    def fixture(self, shard):
        cohort = {f"case-{i:024x}" for i in range(50)}
        rows = []
        for key in shards.partition(cohort, shard):
            i = int(key[5:], 16)
            n = 0 if i < 6 else (2 if i < 41 else 1)
            raw = dict(calls=1, input=100, output=3)
            arm = dict(raw, logical=dict(calls=2,input=200,output=6),
                       status="abstain", verdict="yes", strict=int(n == 0),
                       probes=0, ms=10, retrieval_ms=1)
            for k in ("initial", "sent", "cited"):
                arm[k+"_hits"] = arm[k+"_complete"] = 0
            rows.append(dict(case_id=key, required=n, abstain=n == 0, planner_status="invalid",
                             planner_ms=1, shared_reader=True, category="fixture",
                             arms={a:copy.deepcopy(arm) for a in triage.ARMS}))
        seal = dict(protocol="v8-premise-qa/shard/1", shard=shard, n=25,
                    cohort_sha=shards.cohort_digest(cohort), prediction_sha="a"*64,
                    reader_usage=dict(calls=50,input=5000,output=150), judge_usage=None,
                    formal_gate=False,qa_accuracy=None,actual_cost=None,
                    latency_scope="shared_execution_not_standalone")
        def line(k,r):
            return "2026-12-27T19:00:00Z PREMISE_QA_"+k+" "+json.dumps(r)
        logs = [line("COVERAGE",triage.strip_verdict(r)) for r in rows]
        logs += [line("CONTROL",seal)]
        logs += [line("VERDICT",r) for r in rows]
        logs += [line("RESULT",dict(seal,judge_usage=dict(requested=25,calls=25,input=1000,output=100)))]
        return cohort, logs

    def test_complete_two_shards(self):
        c,a = self.fixture(0)
        _,b = self.fixture(1)
        p = triage.summarize([triage.read_shard(a,c),triage.read_shard(b,c)],c)
        self.assertEqual(p["n"],50)
        self.assertEqual(p["arms"]["guided"]["strict"],6)
        self.assertEqual(p["usage"]["reader_usage"]["calls"],100)
        self.assertFalse(p["formal_gate"])

    def test_reject_partial_duplicate_or_changed_verdict_coverage(self):
        c,a = self.fixture(0)
        for bad in (a[:-1], a+[a[0]], a[:26]+[a[26].replace('"ms": 10','"ms": 11')]+a[27:]):
            with self.assertRaises(ValueError):
                triage.read_shard(bad,c)

    def test_reject_duplicate_shard(self):
        c,a = self.fixture(0)
        p = triage.read_shard(a,c)
        with self.assertRaises(ValueError):
            triage.summarize([p,p],c)
