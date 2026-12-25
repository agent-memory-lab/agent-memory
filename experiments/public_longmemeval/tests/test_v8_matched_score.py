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
