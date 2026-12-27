"""R12-K independent score diagnostics (no real model or benchmark labels)."""
import unittest
from unittest.mock import patch

from experiments.public_longmemeval import v8_retrieval_run as run


class TestRetrievalRun(unittest.TestCase):
    def test_scoring_keeps_missing_packet_separate_from_refusal_and_unresolved(self):
        def proposal(status):
            return dict(status=status, private_answer="Rome" if status == "hypothesis" else "",
                        cited=["a"] if status == "hypothesis" else [], calls=1, input=100, output=4, ms=10)
        def arm(status):
            return dict(packet_status="ready" if status else "over_budget", ranked=["a"],
                        packet=["a"] if status else [], proposal=proposal(status) if status else None,
                        retrieval_ms=2, pack_ms=3)
        rows = [dict(case_id="q", arms=dict(bm25=arm("hypothesis"), e5=arm(None), rrf=arm("abstain"))),
                dict(case_id="r", arms=dict(bm25=arm("abstain"), e5=arm("hypothesis"), rrf=arm(None)))]
        truth = {key:dict(question_id=key if key=="q" else "r_abs", question_type="test",
                          question="Where?", answer="Rome") for key in ("q","r")}
        calls = []
        def judge(row, axis):
            calls.append(row)
            return (None, "unresolved") if row[3] == "ABSTAIN" else (True, "valid")
        report = run.evaluate(dict(rows=rows), truth, {"q":{"a"}, "r":set()}, judge)
        self.assertEqual(len(calls), 4)
        self.assertEqual(report[0]["arms"]["e5"]["verdict"], "no_delivery")
        self.assertEqual(report[0]["arms"]["rrf"]["verdict"], "unresolved")
        result = run.summarize(report, True)
        self.assertFalse(result["formal_gate"])
        self.assertIsNone(result["qa_accuracy"])
        self.assertEqual(result["arms"]["e5"]["counts"]["hypothesis_on_refusal"], 1)
        self.assertEqual(result["arms"]["bm25"]["counts"]["yes_and_all_cited"], 1)
        self.assertEqual(result["arms"]["e5"]["counts"]["packed_complete"], 0)

    def test_verify_rejects_wrong_cohort_before_receipt_or_judge(self):
        with patch.object(run.k, "validate_seal") as validate:
            with self.assertRaises(ValueError):
                run.verify({}, {"fake": {}}, {"fake": {}}, None, {"real"}, [])
            validate.assert_not_called()

    def test_receipt_binds_exact_seal_and_development_order(self):
        keys = {f"case-{i:02}" for i in range(50)}
        seal = dict(run.k.cohort_pins(1024, False),
                    rows=[dict(case_id=k) for k in sorted(keys)])
        receipt = run.verification_receipt(seal, "a" * 64)
        with patch.object(run, "validate_e5") as ledger, patch.object(run, "truth_and_coverage") as coverage:
            with self.assertRaises(ValueError):
                run.verify_receipt(seal, "b" * 64, receipt, keys, [])
            ledger.assert_not_called()
            coverage.assert_not_called()
            run.verify_receipt(seal, "a" * 64, receipt, keys, [])
            ledger.assert_called_once_with(seal)
            coverage.assert_called_once_with(seal, keys, [])

    def test_relational_receipt_isolated_from_k_and_e5(self):
        keys = {f"case-{i:02}" for i in range(50)}
        seal = dict(run.k.cohort_pins(1024, False, relational=True),
                    rows=[dict(case_id=k) for k in sorted(keys)])
        receipt = run.verification_receipt(seal, "a" * 64, relational=True)
        self.assertEqual(receipt["schema"], "v8-relational-verified/1")
        with patch.object(run, "validate_e5") as ledger, patch.object(run, "truth_and_coverage") as coverage:
            with self.assertRaises(ValueError):
                run.verify_receipt(seal, "a" * 64, receipt, keys, [])
            with self.assertRaises(ValueError):
                run.verify_receipt(seal, "b" * 64, receipt, keys, [], relational=True)
            coverage.assert_not_called()
            run.verify_receipt(seal, "a" * 64, receipt, keys, [], relational=True)
            coverage.assert_called_once_with(seal, keys, [])
            ledger.assert_not_called()

    def test_relational_score_reports_additions_and_displaced_evidence(self):
        def arm(packet, cited):
            return dict(packet_status="ready", ranked=["a", "b"], packet=packet,
                        proposal=dict(status="hypothesis", private_answer="Rome", cited=cited,
                                      calls=1, input=100, output=4, ms=10),
                        retrieval_ms=2, pack_ms=3)
        bm25 = arm(["a", "b"], ["a"])
        related = dict(arm(["a", "c"], ["c"]),
                       delta=dict(added=["c"], displaced=["b"]))
        seal = dict(rows=[dict(case_id="q", arms=dict(bm25=bm25, relational=related))])
        truth = {"q":dict(question_id="q", question_type="test", question="Where?", answer="Rome")}
        report = run.evaluate(seal, truth, {"q":{"c"}}, lambda *a: (True, "valid"),
                              relational=True)
        result = run.summarize(report, True, relational=True)
        self.assertEqual(result["arms"]["relational"]["counts"]["added_hits"], 1)
        self.assertEqual(result["arms"]["relational"]["counts"]["displaced"], 1)
        self.assertEqual(result["arms"]["relational"]["counts"]["packed_complete"], 1)
        self.assertEqual(result["arms"]["relational"]["counts"]["ranked_complete"], 0)
        self.assertFalse(result["formal_gate"])
