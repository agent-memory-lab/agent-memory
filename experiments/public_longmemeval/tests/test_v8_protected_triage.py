"""R12-R3 receipt checks; synthetic fixtures are not QA evidence."""
import unittest
from copy import deepcopy
from experiments.public_longmemeval import v8_protected_triage as audit


def row():
    meter=dict(calls=1,input=100,output=4,ms=5)
    judge=dict(calls=1,input=120,output=4,ms=8,verdict="yes",status="valid")
    arm=dict(proposal_status="hypothesis",ranked_hits=1,packed_hits=1,cited_hits=1,
             reader_usage=meter,prompt_sha256="a"*64,response_sha256="b"*64,
             views={k:deepcopy(judge) for k in ("full","cited","correctness")},
             logical_judge_usage=dict(calls=3,input=360,output=12),
             strict="yes",supported_correct=True,support_conflict=False,
             logical_reader_usage=dict(calls=1,input=100,output=4))
    guided=deepcopy(arm)
    guided["logical_reader_usage"]=dict(calls=3,input=1300,output=16)
    return dict(experiment="R12-R3",arm_mapping=dict(audit.MAPPING),
                relation_status="valid",relation_usage=dict(calls=1,input=1000,output=8),
                classified_sources=4,unreviewed_sources=60,packet_changed=False,
                decision_ms=12,review_ms=8,packing_ms=4,required=1,abstain=False,
                planner_status="valid",planner_usage=dict(calls=1,input=200,output=4),
                physical_reader=dict(calls=3,input=1300,output=16),
                arms=dict(control=arm,guided=guided))


class TestAudit(unittest.TestCase):
    def test_exact_physical_and_separate_logical_cost(self):
        actual,_,_=audit.usage(row())
        self.assertEqual(actual["input"],1300)
        self.assertEqual(actual["calls"],3)

    def test_invalid_budget_and_unreviewed_scope(self):
        for key,bad in (("relation_usage",dict(calls=1,input=1025,output=1)),
                        ("classified_sources",9),("unreviewed_sources",61),
                        ("relation_status","invalid"),("decision_ms",2)):
            r=row()
            r[key]=bad
            with self.assertRaises(ValueError):
                audit.usage(r)

    def test_control_cannot_pay_hidden_relation_and_shared_must_match(self):
        r=row()
        r["arms"]["control"]["logical_reader_usage"]=dict(calls=3,input=1300,output=16)
        with self.assertRaises(ValueError):
            audit.usage(r)
        r=row()
        r["arms"]["guided"]["response_sha256"]="c"*64
        with self.assertRaises(ValueError):
            audit.usage(r)

    def test_partial_log_is_not_complete(self):
        with self.assertRaises(ValueError):
            audit.part("PROTECTED_QA_PREDICTIONS 0 "+"a"*64+" {}",set(),0)

    def test_decision_cost_strata_keep_unchanged_overhead(self):
        r=row()
        audit.usage(r)
        d=audit.decision_diagnostics([r])
        u=d["by_packet"]["unchanged"]
        self.assertEqual(u["plan_review_usage"],dict(calls=2,input=1200,output=12))
        self.assertEqual(u["answer_usage_delta"],dict(calls=0,input=0,output=0))
        self.assertEqual(u["total_reader_delta"],u["plan_review_usage"])
        self.assertEqual(u["strict_transitions"],{"yes->yes":1})
        self.assertEqual(d["by_packet"]["changed"]["n"],0)
        self.assertEqual(d["by_relation_status"]["valid"],u)

    def test_decision_diagnostics_signed_cost_and_refusal_denominator(self):
        r=row()
        r["packet_changed"]=True
        a=r["arms"]["guided"]
        a["reader_usage"]=dict(calls=1,input=80,output=3,ms=5)
        a["packed_hits"]=0
        a["cited_hits"]=0
        a["strict"]="no"
        a["supported_correct"]=False
        a["views"]["correctness"]["verdict"]="no"
        a["prompt_sha256"]="c"*64
        a["response_sha256"]="d"*64
        a["logical_reader_usage"]=dict(calls=3,input=1280,output=15)
        r["physical_reader"]=dict(calls=4,input=1380,output=19)
        audit.usage(r)
        d=audit.decision_diagnostics([r,row()])
        c=d["by_packet"]["changed"]
        self.assertEqual(c["answer_usage_delta"],dict(calls=0,input=-20,output=-1))
        self.assertEqual(c["total_reader_delta"],dict(calls=2,input=1180,output=11))
        self.assertEqual(c["coverage"]["complete_regressions"],1)
        self.assertEqual(c["strict_transitions"],{"yes->no":1})
        self.assertEqual(d["all"]["coverage"]["answerable"],2)
        refusal=row()
        refusal["abstain"]=True
        refusal["required"]=0
        self.assertEqual(audit.decision_diagnostics([refusal])["all"]["coverage"]["answerable"],0)
