"""Test diagnostic separation without model inference."""
import unittest
from collections import Counter
from unittest.mock import patch
from pathlib import Path
from experiments.public_longmemeval import v8_matched_score as score
from experiments.public_longmemeval.tests.test_v8_matched_qa import seal_fixture


class TestMatchedScore(unittest.TestCase):
    def test_proposal_and_delivery_have_independent_verdicts(self):
        seal, _, _ = seal_fixture()
        arms = seal["rows"][0]["arms"]
        gold = dict(question_id="q", question_type="temporal", question="Where?", answer="Kyoto")
        calls = []
        def classify(row, axis):
            calls.append(row)
            return True, "valid"
        result = score.score_case(arms, gold, classify)
        self.assertEqual(result["fixed_probe"], dict(proposal="yes", delivery="no_delivery"))
        self.assertEqual(result["adaptive"], dict(proposal="yes", delivery="yes"))
        self.assertEqual(len(calls), 1)
        score.score_case(arms, gold, classify)
        self.assertEqual(len(calls), 2)

    def test_unresolved_bounds_and_no_delivery(self):
        result = score.compare(["yes", "unresolved", "no_delivery", "no"],
                               ["no", "yes", "unresolved", "no_delivery"])
        self.assertEqual(result["resolved_pairs"], 2)
        self.assertEqual(result["full_delta_bounds_pp"], [-25.0, 25.0])

    def test_strict_verdict_does_not_treat_wrong_state_as_success(self):
        for abstain, status, raw, expected in (
                (True, "hypothesis", "yes", "no"),
                (False, "abstain", "yes", "no"),
                (True, "hypothesis", "unresolved", "no"),
                (True, "abstain", "unresolved", "unresolved"),
                (False, "hypothesis", "yes", "yes"),
                (True, "abstain", "yes", "yes"),
                (True, "partial", "no_delivery", "no_delivery")):
            row = dict(abstain=abstain, arms={"fixed_probe": {
                "proposal_status": status, "proposal_verdict": raw}})
            self.assertEqual(score.strict_verdict(row, "fixed_probe", "proposal"), expected)
            self.assertEqual(row["arms"]["fixed_probe"]["proposal_verdict"], raw)

    def test_strict_summary_separates_raw_yes_and_refusal_mismatch(self):
        rows = []
        for abstain in (False, True):
            arms = {}
            for policy in score.matched.POLICIES:
                status = "abstain" if abstain and policy != "fixed_probe" else "hypothesis"
                arm = dict(calls=2, input=10, output=2, probes=0, initial_complete=0,
                           sent_complete=0, ms=1.0, retrieval_ms=0.1)
                for channel in score.CHANNELS:
                    arm.update({channel + "_status": status, channel + "_verdict": "yes",
                                channel + "_cited_complete": 0})
                arms[policy] = arm
            rows.append(dict(abstain=abstain, arms=arms))
        report = score.summarize(rows, True)
        fixed = report["arms"]["fixed_probe"]
        self.assertEqual(fixed["counts"]["delivery_yes"], 2)
        self.assertEqual(fixed["counts"]["delivery_strict_yes"], 1)
        self.assertEqual(fixed["counts"]["delivery_yes_wrong_state"], 1)
        self.assertEqual(fixed["delivery_tokens_per_strict_yes"], 24)
        self.assertEqual(report["strict_paired"]["fixed_probe_minus_review_only/delivery/all"]
                         ["full_delta_bounds_pp"], [-50.0, -50.0])
        self.assertFalse(report["formal_gate"])
        self.assertIsNone(report["qa_accuracy"])

    def test_unresolved_is_not_failure_verdict(self):
        seal, _, _ = seal_fixture()
        gold = dict(question_id="q", question_type="temporal", question="Where?", answer="Kyoto")
        def classify(row, axis):
            return None, "invalid"
        result = score.score_case(seal["rows"][0]["arms"], gold, classify)
        self.assertEqual(result["adaptive"]["delivery"], "unresolved")
        self.assertEqual(result["fixed_probe"]["delivery"], "no_delivery")

class TestJudgeMeter(unittest.TestCase):
    def test_lazy_and_bounded_physical_ledger(self):
        usage, opened = Counter(), []
        def factory():
            opened.append(True)
            def classify(row, axis):
                usage.update(calls=1, input=10, output=1)
                return True, "valid"
            return classify, usage
        judge = score.JudgeMeter(factory)
        self.assertEqual(judge.ledger()["calls"], 0)
        self.assertFalse(opened)
        for _ in range(score.JUDGE_LIMIT):
            self.assertEqual(judge((), "official"), (True, "valid"))
        with self.assertRaisesRegex(ValueError, "calibration allowance exceeded"):
            judge((), "official")
        self.assertEqual(len(opened), 1)
        self.assertEqual(judge.ledger(), dict(requested=150, calls=150, input=1500, output=150))
        usage["calls"] += 1
        with self.assertRaises(ValueError):
            judge.ledger()

    def test_pre_dispatch_rejection_is_not_physical_call(self):
        usage = Counter()
        def classify(row, axis):
            raise ValueError("reserved control token")
        judge = score.JudgeMeter(lambda: (classify, usage))
        with self.assertRaisesRegex(ValueError, "reserved control token"):
            judge((), "official")
        self.assertEqual(judge.ledger(), dict(requested=1, calls=0, input=0, output=0))

    def test_semantic_requires_both_pins_before_loading_inputs(self):
        with patch.object(score.original, "verify_protocol") as verify:
            with self.assertRaisesRegex(ValueError, "both evaluator and judge weights"):
                score.main(Path("missing"), "digest", Path("missing"), upstream=Path("missing"))
            verify.assert_not_called()
