"""R12-G matched Reader packet tests, no model downloads."""
import unittest

from experiments.public_longmemeval import v8_reader_diagnostic as probe
from experiments.public_longmemeval import v8_active_qa as qa
from experiments.public_longmemeval.public_retrieval import BlindSession


class TestReaderDiagnostic(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="case-test", question="When?",
                      question_date="2026-03-01T00:00:00+00:00")
        self.pool = {
            "a": BlindSession("a", "2026-02-01T00:00:00+00:00", "user: Friday"),
            "b": BlindSession("b", "2026-02-02T00:00:00+00:00", "user: Monday"),
            "future": BlindSession("future", "2026-04-01T00:00:00+00:00", "user: Sunday"),
        }

    def test_exact_packet_and_same_answer_grammar(self):
        prompts = []
        def predict(prompt):
            prompts.append(prompt)
            return "2: Monday", len(prompt), 5
        result = probe.run_pair(self.q, self.pool, ["a", "b"], len, predict)
        self.assertEqual(len(prompts), 2)
        self.assertEqual(prompts[0].split("<|im_start|>user", 1)[1],
                         prompts[1].split("<|im_start|>user", 1)[1])
        self.assertNotEqual(result["arms"]["direct"]["prompt_sha256"],
                            result["arms"]["guided"]["prompt_sha256"])
        self.assertEqual(result["arms"]["direct"]["response_sha256"],
                         result["arms"]["guided"]["response_sha256"])
        self.assertEqual(result["arms"]["guided"]["cited"], ["b"])
        self.assertEqual(result["delivery_status"], "partial")

    def test_missing_future_and_budget_never_dispatch(self):
        def forbidden(_):
            self.fail("unexpected model call")
        for keys, expected in ((["a", "missing"], "not_visible"),
                               (["a", "future"], "not_visible")):
            self.assertEqual(probe.run_pair(self.q, self.pool, keys, len, forbidden)["status"],
                             expected)
        self.assertEqual(probe.run_pair(self.q, self.pool, ["a"], len, forbidden,
                                        limit=1)["status"], "over_budget")
        for keys in ([], ["a", "a"]):
            with self.assertRaises(ValueError):
                probe.run_pair(self.q, self.pool, keys, len, forbidden)

    def test_bad_receipt_stops_before_second_call(self):
        calls = []
        def predict(prompt):
            calls.append(prompt)
            return "1: Friday", len(prompt) + 1, 5
        with self.assertRaises(ValueError):
            probe.run_pair(self.q, self.pool, ["a"], len, predict)
        self.assertEqual(len(calls), 1)

    def test_parse_does_not_promote_unsupported_or_multiline(self):
        for raw in ("2: Monday", "1: Friday\nextra", "1: ABSTAIN", "<think>1: Friday"):
            self.assertEqual(probe.proposal(raw, ["a"])["status"], "invalid")
        self.assertEqual(probe.proposal("ABSTAIN", ["a"])["status"], "abstain")

    def test_guided_budget_is_checked_before_direct(self):
        count = lambda text: qa.INPUT + int(probe.GUIDED in text)
        self.assertEqual(probe.prepare_packet(self.q, self.pool, ["a"], count)["status"],
                         "over_budget")
