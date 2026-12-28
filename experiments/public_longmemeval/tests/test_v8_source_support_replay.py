"""Offline P3 contracts, not actual semantic accuracy."""
import unittest
from experiments.public_longmemeval import v8_active_qa as qa
from experiments.public_longmemeval import v8_source_support_replay as replay


class TestSourceSupportReplay(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="case", question="What color did I choose?",
                      question_date="2024-06-02T00:00:00+00:00")
        self.rec = dict(case_id="case", sessions=[
            dict(source_id="s1", occurred_at="2024-05-01T00:00:00+00:00",
                 turns=[dict(role="user", content="I chose blue."),
                        dict(role="user", content="Correction: I chose teal.")]),
            dict(source_id="s2", occurred_at="2024-07-01T00:00:00+00:00",
                 turns=[dict(role="user", content="I chose amber.")])])
        self.keys = ["s1.t0000", "s1.t0001"]
        self.pool = qa.projection(self.rec, self.q["question_date"])
        self.prompt = qa.prompt(qa.ANSWER, self.q, [self.pool[k] for k in self.keys])

    def sealed(self, raw):
        return replay.freeze(self.q, self.rec, self.keys, self.prompt, raw)

    def test_subset_does_not_override_full_counterevidence(self):
        s = self.sealed("1: blue")
        calls = []
        def classify(payload, axis):
            calls.append(payload)
            self.assertEqual(set(payload), {"question", "evidence", "answer"})
            self.assertIn(self.q["question_date"], payload["question"])
            return len(payload["evidence"]) == 1, "valid"
        result = replay.review(self.q, self.rec, s, replay.fingerprint(s), classify)
        self.assertEqual((result["full"], result["cited"]), ("no", "yes"))
        self.assertEqual(len(calls), 2)
        self.assertFalse(result["delivery_authorized"])
        self.assertNotIn("blue", str(result))
        self.assertNotIn("amber", str(calls))

    def test_identical_views_reuse_one_classifier_attempt(self):
        s = self.sealed("2,1: teal")
        calls = []
        result = replay.review(self.q, self.rec, s, replay.fingerprint(s),
                               lambda *a: (calls.append(a) is None, "valid"))
        self.assertEqual((result["logical_requests"], result["classifier_attempts"]), (2, 1))
        self.assertEqual(len(calls), 1)

    def test_tampering_and_source_drift_block_before_calls(self):
        s = self.sealed("1: blue")
        digest = replay.fingerprint(s)
        calls = []
        with self.assertRaises(ValueError):
            replay.review(self.q, self.rec, dict(s, raw="2: teal"), digest, lambda *a: calls.append(a))
        self.rec["sessions"][0]["turns"][0]["content"] = "I chose black."
        with self.assertRaises(ValueError):
            replay.review(self.q, self.rec, s, digest, lambda *a: calls.append(a))
        self.assertEqual(calls, [])

    def test_future_and_mismatched_prompt_rejected(self):
        with self.assertRaises(ValueError):
            replay.freeze(self.q, self.rec, ["s2.t0000"], self.prompt, "1: amber")
        with self.assertRaises(ValueError):
            replay.freeze(self.q, self.rec, self.keys, self.prompt + "x", "1: blue")

    def test_budget_block_and_abstention_not_success(self):
        s = self.sealed("1: blue")
        calls = []
        def blocked(*a):
            calls.append(a)
            raise ValueError("calibration allowance exceeded")
        result = replay.review(self.q, self.rec, s, replay.fingerprint(s), blocked)
        self.assertEqual((result["full"], result["cited"]), ("unresolved", "unresolved"))
        self.assertEqual(len(calls), 2)
        for raw in ("ABSTAIN", "99: blue"):
            s = self.sealed(raw)
            result = replay.review(self.q, self.rec, s, replay.fingerprint(s), blocked)
            self.assertEqual(result["classifier_attempts"], 0)
            self.assertEqual(result["full"], "not_applicable")
