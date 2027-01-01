"""No model, labels or real corpus in the same-pool preflight contracts."""
import json
import unittest
from unittest.mock import patch

from experiments.public_longmemeval import v8_relation_preflight as p


class TestRelationPreflight(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="test", question="Alice travel",
                      question_date="2026-03-01T00:00:00+00:00")
        self.record = dict(case_id="test", sessions=[
            dict(source_id="a", occurred_at="2026-01-01T00:00:00+00:00",
                 turns=[dict(role="user", content="Alice plans travel."),
                        dict(role="assistant", content="Alice travels to Rome.")]),
            dict(source_id="b", occurred_at="2026-02-01T00:00:00+00:00",
                 turns=[dict(role="user", content="Alice travel bag.")]),
            dict(source_id="c", occurred_at="2026-02-02T00:00:00+00:00",
                 turns=[dict(role="user", content="Alice travel shoes.")]),
            dict(source_id="future", occurred_at="2026-04-01T00:00:00+00:00",
                 turns=[dict(role="user", content="Alice travels later.")]),
        ])
        self.rank = ["a.t0000", "b.t0000", "c.t0000", "a.t0001"]

    @staticmethod
    def meter(prompt):
        # Controlled complete template meter, not a real tokenizer.
        body = json.loads(prompt.split("<|im_start|>user\n")[1].split("<|im_end|>")[0])
        return 128 + 128 * len(body["evidence"])

    def plan(self, rank=None):
        with patch.object(p.qa, "bm25", return_value=self.rank if rank is None else rank):
            return p.plan_case(self.q, self.record, self.meter, limit=512, core_limit=256)

    def test_same_pool_and_fixed_core(self):
        row = self.plan()
        self.assertEqual(row["core"], ["a.t0000"])
        self.assertEqual(row["arms"]["full"]["packet"], self.rank[:3])
        self.assertEqual(row["arms"]["lexical"]["packet"], self.rank[:3])
        self.assertEqual(row["arms"]["relation"]["packet"], ["a.t0000", "a.t0001", "b.t0000"])
        self.assertEqual(row["added"], ["a.t0001"])
        self.assertEqual(row["displaced"], ["c.t0000"])
        self.assertTrue(row["membership_changed"] and row["prompt_changed"])
        for arm in row["arms"].values():
            self.assertEqual(arm["prompt_tokens"], 512)
            self.assertLessEqual(set(arm["packet"]), set(row["ranked"]))

    def test_never_expand_beyond_ranked_or_bridge(self):
        row = self.plan(self.rank[:3])
        self.assertFalse(row["membership_changed"] or row["prompt_changed"])
        # A filtered intervening occurrence must not be bridged.
        self.record["sessions"][0]["turns"].insert(1, dict(role="assistant", content=""))
        row = self.plan(["a.t0000", "b.t0000", "c.t0000", "a.t0002"])
        self.assertFalse(row["membership_changed"] or row["prompt_changed"])

    def test_invalid_rank_and_future_rejected(self):
        for rank in (["future.t0000"], ["a.t0000", "a.t0000"]):
            with self.subTest(rank=rank), self.assertRaises(ValueError):
                self.plan(rank)

    def test_empty_template_and_invalid_meter(self):
        row = p.plan_case(self.q, self.record, lambda _: 257, limit=256, core_limit=192)
        self.assertFalse(row["comparable"])
        self.assertTrue(all(v["status"] == "over_budget" and not v["packet"]
                            for v in row["arms"].values()))
        with self.assertRaises(ValueError):
            p.plan_case(self.q, self.record, lambda _: True)
        with self.assertRaises(ValueError):
            p.plan_case(self.q, self.record, self.meter, limit=512, core_limit=512)

    def test_cohort_summary_separates_membership_and_no_change(self):
        queries = {f"dev-{i:02}": dict(self.q, case_id=f"dev-{i:02}") for i in range(50)}
        corpus = {k: dict(self.record, case_id=k) for k in queries}
        with patch.object(p.qa, "dev_inputs", return_value=(queries, corpus)), \
                patch.object(p.qa, "bm25", return_value=self.rank):
            report = p.preflight(None, self.meter, limit=512, core_limit=256)
        self.assertEqual(report["summary"]["membership_changed"], 50)
        self.assertEqual(report["summary"]["logical_ready_prompts"], 150)
        self.assertEqual(report["summary"]["distinct_ready_prompts"], 100)
        self.assertEqual(report["summary"]["reader_calls"], 0)
        self.assertEqual([r["case_id"] for r in report["rows"]], sorted(queries))
        self.assertNotIn("Alice travels to Rome.", json.dumps(report))
