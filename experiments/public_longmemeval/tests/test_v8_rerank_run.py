"""R12-O paired real-path contracts; no model weights or gold inputs."""
import copy
from collections import Counter
import unittest

from experiments.public_longmemeval import v8_rerank_run as run


class TestPairedRerank(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="q", question="Alice travel", question_date="2026-03-01T00:00:00+00:00")
        self.record = dict(case_id="q", sessions=[
            dict(source_id="a", occurred_at="2026-01-01T00:00:00+00:00",
                 turns=[dict(role="user", content="Alice travels to Rome.")]),
            dict(source_id="b", occurred_at="2026-02-01T00:00:00+00:00",
                 turns=[dict(role="user", content="Travel destination is Paris.")]),
            dict(source_id="c", occurred_at="2026-04-01T00:00:00+00:00",
                 turns=[dict(role="user", content="Future information.")]),
        ])
        self.physical = Counter()

    def count(self, prompt):
        return len(prompt) // 3 + 1

    def predict(self, prompt):
        self.assertNotIn("Future information.", prompt)
        n = self.count(prompt)
        self.physical.update(calls=1, input=n, output=5)
        return "1: Rome", n, 5

    @staticmethod
    def semantic(*args):
        return ["a.t0000", "b.t0000"]

    @staticmethod
    def identical(question, rows):
        return [r.source_id for r in rows]

    @staticmethod
    def reversed(question, rows):
        return [r.source_id for r in reversed(rows)]

    def test_exact_prompt_sharing_only_two_arms(self):
        row = run.run_case(self.q, self.record, self.count, self.predict, self.physical,
                           self.semantic, self.identical)
        self.assertEqual(set(row["arms"]), set(run.ARMS))
        self.assertEqual(row["usage"]["calls"], 2)
        self.assertEqual(row["physical_usage"]["calls"], 1)
        self.assertEqual(row["arms"]["rrf"]["proposal"], row["arms"]["reranked"]["proposal"])

    def test_distinct_prompt_and_invalid_pool(self):
        row = run.run_case(self.q, self.record, self.count, self.predict, self.physical,
                           self.semantic, self.reversed, reverse=True)
        self.assertEqual(row["physical_usage"]["calls"], 2)
        self.assertNotEqual(row["arms"]["rrf"]["proposal"]["prompt_sha256"],
                            row["arms"]["reranked"]["proposal"]["prompt_sha256"])
        with self.assertRaises(ValueError):
            run.run_case(self.q, self.record, self.count, self.predict, self.physical,
                         self.semantic, lambda *args: ["c.t0000"])
        self.assertEqual(self.physical["calls"], 2)

    def test_independent_replay_rejects_tampered_sharing_and_rank(self):
        queries = {f"case-{i:02}": dict(self.q, case_id=f"case-{i:02}") for i in range(50)}
        corpus = {key: dict(self.record, case_id=key) for key in queries}
        rows = [run.run_case(queries[key], corpus[key], self.count, self.predict,
                             self.physical, self.semantic, self.identical) for key in sorted(queries)]
        logical = Counter()
        for row in rows:
            logical.update(row["usage"])
        seal = dict(run.pins(), rows=rows, usage=run.meter(logical),
                    physical_usage=run.meter(self.physical))
        self.assertEqual(len(run.validate(seal, queries, corpus, self.count, set(queries))), 50)
        self.assertEqual(seal["physical_usage"]["calls"], 50)
        for field in ("rank", "receipt", "response"):
            bad = copy.deepcopy(seal)
            r = bad["rows"][0]
            if field == "rank":
                r["arms"]["reranked"]["ranked"] = ["a.t0000"]
            elif field == "receipt":
                r["physical_usage"]["calls"] += 1
            else:
                r["arms"]["reranked"]["proposal"]["response_sha256"] = "a" * 64
            with self.subTest(field=field), self.assertRaises(ValueError):
                run.validate(bad, queries, corpus, self.count, set(queries))

    def test_score_uses_rrf_as_control(self):
        rows = [dict(case_id="q", arms={name:dict(
            packet_status="ready", ranked=["a"], packet=["a"], retrieval_ms=2, pack_ms=3,
            proposal=dict(status="hypothesis", private_answer="Rome", cited=["a"],
                          calls=1, input=100, output=4, ms=5)) for name in run.ARMS})]
        truth = {"q":dict(question_id="q", question_type="test", question="Where?", answer="Rome")}
        output = run.common.evaluate(dict(rows=rows), truth, {"q":{"a"}},
                                     lambda *args: (True, "valid"), names=run.ARMS)
        report = run.common.summarize(output, True, names=run.ARMS)
        self.assertIn("reranked_minus_rrf/all", report["paired"])
        self.assertFalse(report["formal_gate"])

    def test_strict_state_and_private_commitments(self):
        proposal = dict(prompt_sha256="a" * 64, response_sha256="b" * 64)
        frozen = dict(case_id="q", arms={name:dict(proposal=proposal) for name in run.ARMS},
                      physical_usage=dict(calls=1, input=100, output=4),
                      usage=dict(calls=2, input=200, output=8))
        row = dict(case_id="q", abstain=True, arms={
            "rrf":dict(proposal_status="hypothesis", verdict="yes", input=100, output=4),
            "reranked":dict(proposal_status="abstain", verdict="yes", input=100, output=4)})
        result = run.annotate_diagnostics(dict(rows=[frozen]), [row], True)
        self.assertEqual(row["arms"]["rrf"]["strict_verdict"], "no")
        self.assertEqual(row["arms"]["reranked"]["strict"], 1)
        self.assertEqual(row["arms"]["rrf"]["prompt_sha256"], "a" * 64)
        self.assertEqual(result["arms"]["rrf"]["correct_refusal"], 0)
        self.assertEqual(result["arms"]["reranked"]["correct_refusal"], 1)
        self.assertIn("reranked_minus_rrf/refusal", result["paired"])
