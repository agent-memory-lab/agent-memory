import json
import unittest
from types import SimpleNamespace

from experiments.public_longmemeval import v8_active_qa as qa
from experiments.public_longmemeval import v8_calendar_hint_qa as hints
from experiments.public_longmemeval import v8_fixed_reader_preflight as fixed


def row(text):
    date = "2024-03-01T10:00:00+00:00"
    r = dict(case_id="a", question="When did the event occur?", date=date,
             evidence=[dict(source_id="x", date=date, text=text)])
    q = dict(case_id="a", question=r["question"], question_date=date)
    raw = qa.prompt(qa.ANSWER, q, [SimpleNamespace(occurred_at=date, text=text)])
    r.update(original_prompt_sha256=fixed.digest(raw), original_input=100)
    expected = dict(case_id="a", prompt_sha256=fixed.digest(raw), input=100)
    return r, expected, raw


class CalendarHintTests(unittest.TestCase):
    def test_exact_packet_conditional_only(self):
        r, expected, raw = row("user: I did not arrive yesterday; Bob plans to arrive tomorrow.")
        p, n, k, status = hints.prompt_for(r, expected, lambda s: 100 if s == raw else 200)
        self.assertEqual((n,k,status), (200,2,"eligible"))
        body = json.loads(p.split("<|im_start|>user\n")[1].split("<|im_end|>")[0])
        self.assertEqual(body["evidence"], [[1,r["date"],r["evidence"][0]["text"]]])
        self.assertEqual([x[-2:] for x in body["conditional_calendar_candidates"]],
                         [["2024-02-29","2024-02-29"],["2024-03-02","2024-03-02"]])
        self.assertIn("NOT event facts", p)
        self.assertIn("negation", p)
        r["evidence"][0]["text"] += "!"
        with self.assertRaises(ValueError):
            hints.prompt_for(r, expected, lambda _: 100)

    def test_no_hint_and_over_budget_never_generated(self):
        a, exp, raw = row("user: I arrived.")
        self.assertEqual(hints.prompt_for(a, exp, lambda _: 100), (raw,100,0,"no_hint"))
        b, exp, old = row("user: yesterday")
        p = hints.prompt_for(b, exp, lambda s: 100 if s == old else 1025)
        self.assertEqual(p[-1],"over_budget")
        prompts = {"a":(a,raw,100,0,"no_hint"), "b":(b,*p)}
        def never(*args):
            self.fail("no generation on no-hint or oversize")
        rows = hints.collect(prompts, ["a","b"], never)
        hints.verify_rows(rows, prompts, ["a","b"])
        self.assertEqual([x["finish"] for x in rows], ["not_run","not_run"])

    def test_receipt_replay_and_unverified_eligibility(self):
        a, exp, raw = row("assistant: She said yesterday.")
        p = hints.prompt_for(a, exp, lambda s: 100 if s == raw else 200)
        prompts = {"a":(a,*p)}
        rows = hints.collect(prompts, ["a"], lambda s,n: dict(raw="ABSTAIN",finish="stop",output=1,ms=1))
        hints.verify_rows(rows, prompts, ["a"])
        rows[0]["hint_count"] = 0
        with self.assertRaises(ValueError):
            hints.verify_rows(rows, prompts, ["a"])


if __name__ == "__main__":
    unittest.main()
