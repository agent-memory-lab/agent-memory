from hashlib import sha256
import unittest

from experiments.public_longmemeval import v8_sealed_four_arm as s


class Sealed(unittest.TestCase):
    def test_commitment(self):
        item = dict(status="hypothesis", private_answer="One", calls=1,
                    answer_digest=sha256(b"one").hexdigest())
        self.assertEqual(s.response(item), "One")
        for update in [dict(calls=0), dict(private_answer="Two"), dict(status="abstain")]:
            self.assertRaises(ValueError, s.response, {**item, **update})

    def test_no_credit_for_missing_or_unresolved(self):
        item = dict(status="abstain", private_answer="", calls=1, answer_digest=None)
        arms = {k:item for k in s.ARMS}
        arms["dense"] = dict(item, status="over_budget", calls=0)
        calls = []
        def classify(row, axis):
            calls.append(row)
            return None, "invalid"
        gold = dict(question_id="q_abs", question="q", question_type="single-session-user", answer="none")
        result = s.evaluate(arms, gold, classify)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][4])
        self.assertEqual(result["dense"], "no_delivery")
        self.assertEqual(result["bm25"], "unresolved")
        self.assertNotIn("none", str(result))
        self.assertRaises(ValueError, s.evaluate, {}, gold, classify)

    def test_paired(self):
        p = s.paired([1, 0, 0, -1])
        self.assertEqual((p["gains"], p["losses"], p["delta_pp"]), (1, 1, 0))
