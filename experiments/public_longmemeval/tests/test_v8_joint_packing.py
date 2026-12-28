"""Contract tests only, not evidence of QA or retrieval gains."""
from types import SimpleNamespace
import unittest

from experiments.public_longmemeval import v8_active_qa as qa
from experiments.public_longmemeval import v8_joint_packing as joint


class TestJointPacking(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="case", question="Compare alpha and beta",
                      question_date="2024-06-02T00:00:00+00:00")
        self.pool = {
            "s1.t0000": SimpleNamespace(occurred_at="2024-05-01", text="user: alpha " + "filler "*25),
            "s2.t0000": SimpleNamespace(occurred_at="2024-05-02", text="user: alpha"),
            "s3.t0000": SimpleNamespace(occurred_at="2024-05-03", text="user: beta"),
            "outside.t0000": SimpleNamespace(occurred_at="2024-05-03", text="user: alpha beta"),
        }
        self.ranked = tuple(self.pool)[:3]

    def count(self, prompt):
        return len(prompt)

    def cost(self, keys):
        return self.count(qa.prompt(qa.ANSWER, self.q, [self.pool[k] for k in keys]))

    def test_complementary_packet_and_same_pool(self):
        limit = max(self.cost(self.ranked[:1]), self.cost(self.ranked[1:]))
        self.assertGreater(self.cost(self.ranked[:2]), limit)
        a = joint.compare(self.q,self.pool,self.ranked,self.count,limit)
        self.assertEqual(a["control"], self.ranked[:1])
        self.assertEqual(a["joint"], self.ranked[1:])
        self.assertLessEqual(a["joint_tokens"], limit)
        self.assertEqual(a, joint.compare(self.q,self.pool,self.ranked,self.count,limit))

    def test_exact_rendered_cost_and_no_escape(self):
        # Non-additive rendering overhead must be checked on the actual packet.
        def count(prompt):
            return len(prompt) + (1000 if "alpha" in prompt and "user: beta" in prompt
                                  and "user: alpha" in prompt else 0)
        limit = self.cost(self.ranked[1:])
        a = joint.compare(self.q,self.pool,self.ranked,count,limit)
        for arm in ("control","joint"):
            self.assertTrue(set(a[arm]) <= set(self.ranked))
            self.assertLessEqual(count(qa.prompt(qa.ANSWER,self.q,[self.pool[k] for k in a[arm]])),limit)
        self.assertLessEqual(a["trials"], joint.MAX_TRIALS)

    def test_invalid_pool_and_counter(self):
        for ranked in (("absent",), ("s1.t0000","s1.t0000")):
            with self.assertRaises(ValueError):
                joint.compare(self.q,self.pool,ranked,self.count,512)
        with self.assertRaises(ValueError):
            joint.compare(self.q,self.pool,self.ranked,lambda _: True,512)

    def test_over_budget_question_and_no_terms(self):
        a = joint.compare(self.q,self.pool,self.ranked,self.count,1)
        self.assertEqual(a["joint"], ())
        self.assertEqual(a["stop"], "template_over_budget")
        q = dict(self.q, question="What is it?")
        a = joint.compare(q,self.pool,self.ranked,self.count,10000)
        self.assertEqual(a["joint"], a["control"])

    def test_blind_projection_excludes_future(self):
        r = dict(case_id="case", sessions=[
            dict(source_id="s1",occurred_at="2024-05-01T00:00:00+00:00",
                 turns=[dict(role="user",content="alpha beta")]),
            dict(source_id="s2",occurred_at="2024-07-01T00:00:00+00:00",
                 turns=[dict(role="user",content="alpha beta future")])])
        pool, ranked, result = joint.orders(self.q,r,self.count,10000)
        self.assertNotIn("s2.t0000",pool)
        self.assertTrue(set(result["joint"]) <= set(ranked))
