"""Fixed append is a control; tests assert packet and budget invariants only."""
import unittest
from types import SimpleNamespace
from experiments.public_longmemeval import v8_append_control_preflight as probe


class TestAppendControl(unittest.TestCase):
    def setUp(self):
        self.q = dict(question="What happened?", question_date="2026-01-01")
        self.pool = {k: SimpleNamespace(text=v, occurred_at="2025-01-01")
                     for k, v in (("long","a"*200),("left","b"*10),("right","c"*10))}
        self.order = ("long","left","right")
        self.count = len

    def test_retains_small_packet_when_direct_large_packet_displaces_it(self):
        count, q, pool = self.count, self.q, self.pool
        base = count(probe.qa.prompt(probe.qa.ANSWER, q, []))
        small = probe.qa.pack(q, pool, self.order, count, base+100)
        self.assertEqual(small, ("left","right"))
        large = count(probe.qa.prompt(probe.qa.ANSWER, q, [pool["long"],pool["left"]]))
        direct = probe.qa.pack(q, pool, self.order, count, large)
        nested = probe.append_control(q, pool, self.order, count, large, small)
        self.assertNotEqual(direct, nested)
        self.assertEqual(nested[:len(small)], small)
        self.assertLessEqual(probe.packet(q, pool, nested, count, large)["tokens"], large)

    def test_rejects_unbound_duplicate_or_over_budget_prefix(self):
        for prefix, limit in ((("left","left"),10000), (("missing",),10000),
                              (("left",),1)):
            with self.subTest(prefix=prefix):
                with self.assertRaises((ValueError, AssertionError)):
                    probe.append_control(self.q,self.pool,self.order,self.count,limit,prefix)

    def test_audit_counts_actual_difference_not_just_budget(self):
        row = dict(case_id="x",ranked=["left","right"],direct={},append={})
        for b in map(str,probe.BUDGETS):
            row["direct"][b] = dict(keys=["left"],tokens=100,sha256="a")
            row["append"][b] = dict(keys=["left","right"],tokens=110,sha256="b")
        result = probe.audit(row,{"left","right"})
        self.assertFalse(result["budgets"]["1024"]["direct_whole"])
        self.assertTrue(result["budgets"]["1024"]["append_whole"])
        self.assertFalse(probe.audit(row,None)["budgets"]["1024"]["append_whole"])


if __name__ == "__main__":
    unittest.main()
