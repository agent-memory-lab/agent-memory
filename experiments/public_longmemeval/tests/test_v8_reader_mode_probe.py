import unittest
from types import SimpleNamespace

from experiments.public_longmemeval import v8_active_qa as qa
from experiments.public_longmemeval import v8_reader_mode_probe as m


class ReaderModeProbeTest(unittest.TestCase):
    def setUp(self):
        self.query = dict(question="When?", question_date="2026-01-20")
        self.rows = [SimpleNamespace(occurred_at="2026-01-10", text="user: Monday")]
        self.legacy = qa.prompt(qa.ANSWER, self.query, self.rows)

    def render(self, messages, thinking):
        self.assertEqual(messages[0], dict(role="system", content=qa.ANSWER))
        self.assertEqual(messages[1]["role"], "user")
        self.assertIn("user: Monday", messages[1]["content"])
        return self.legacy[:-len(m.CLOSED)] + m.OPEN if thinking else self.legacy

    def plan(self):
        return m.requests(self.query, self.rows, self.render, lambda s: 100)

    def result(self, text, finish="stop", out=20, inp=100):
        return dict(usage=dict(prompt_tokens=inp, completion_tokens=out),
                    choices=[dict(text=text, finish_reason=finish)])

    def test_exact_common_evidence_and_budget(self):
        a, b, c = self.plan()
        self.assertEqual(a.prompt, b.prompt)
        self.assertEqual(a.prompt[:-len(m.CLOSED)], c.prompt[:-len(m.OPEN)])
        self.assertEqual([a.output_limit, b.output_limit, c.output_limit], [64, 512, 512])

    def test_template_ignored_or_changed(self):
        for render in (lambda _, thinking: self.legacy,
                       lambda _, thinking: self.render(_, thinking).replace("Monday", "Tuesday")):
            with self.assertRaises(ValueError):
                m.requests(self.query, self.rows, render, lambda s: 100)

    def test_common_budget_is_checked_before_dispatch(self):
        with self.assertRaises(ValueError):
            m.requests(self.query, self.rows, self.render,
                       lambda s: 1025 if s.endswith(m.OPEN) else 1024)

    def test_final_answer_uses_same_grammar_and_full_usage(self):
        a, _, c = self.plan()
        direct = m.completion(a, self.result("1: Monday"), ("a",))
        thought = m.completion(c, self.result("Reasoning\n</think>\n\n1: Monday", out=120), ("a",))
        self.assertEqual(direct["proposal"], thought["proposal"])
        self.assertEqual(thought["proposal"]["status"], "hypothesis")
        self.assertEqual(thought["output"], 120)
        self.assertNotIn("Reasoning", str(thought))

    def test_truncation_or_malformed_thinking_never_abstains(self):
        a, _, c = self.plan()
        for request, text, finish in (
            (a, "ABSTAIN", "length"),
            (c, "ABSTAIN", "stop"),
            (c, "reason</think>ABSTAIN</think>", "stop"),
            (c, "<think>reason</think>ABSTAIN", "stop"),
            (c, "reason</think>1: Monday", "length"),
            (a, "</think>ABSTAIN", "stop"),
        ):
            with self.subTest(text=text, finish=finish):
                observed = m.completion(request, self.result(text, finish), ("a",))
                self.assertEqual(observed["proposal"]["status"], "invalid")
                self.assertNotEqual(observed["status"], "complete")

    def test_bad_receipts_fail_closed(self):
        a, _, c = self.plan()
        for request, inp, out in ((a, 101, 20), (a, 100, 65), (c, 100, 513),
                                  (c, 100, -1), (a, 100, True)):
            with self.assertRaises(ValueError):
                m.completion(request, self.result("1: Monday", inp=inp, out=out), ("a",))
