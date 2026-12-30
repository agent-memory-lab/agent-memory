"""Question-only endpoint control contract; no actual model calls."""
import unittest
from unittest.mock import patch

from experiments.public_longmemeval import v8_endpoint_rag_preflight as probe


class TestEndpointRAG(unittest.TestCase):
    def test_no_explicit_endpoints_preserves_rank(self):
        with patch.object(probe, "explicit_endpoints", return_value=()), \
             patch.object(probe.qa, "bm25", return_value=["b", "a"]) as search:
            self.assertEqual(probe.rank("question", {"a": 1, "b": 2}),
                             (("b", "a"), ("b", "a"), 0))
            self.assertEqual(search.call_count, 1)

    def test_rank_fuses_only_visible_keys_and_has_stable_ties(self):
        with patch.object(probe, "explicit_endpoints", return_value=("left", "right")), \
             patch.object(probe.qa, "bm25", side_effect=[["a","b"], ["c","a"], ["c","b"]]):
            base, fused, n = probe.rank("question", {"a": 1, "b": 2, "c": 3})
        self.assertEqual(base, ("a", "b"))
        self.assertEqual(fused, ("c", "a", "b"))
        self.assertEqual(n, 2)

    def test_audit_does_not_confuse_partial_and_whole(self):
        row = dict(case_id="dev", endpoint_count=2, arms={
            "bm25": dict(ranked=["a","b"], budgets={"512": dict(keys=["a"], tokens=400, over_budget=False)}),
            "endpoint_rrf": dict(ranked=["a","b"], budgets={"512": dict(keys=["a","b"], tokens=500, over_budget=False)})})
        a = probe.audit(row, {"a","b"})
        self.assertEqual(a["arms"]["bm25"]["candidate_hits"], 2)
        self.assertFalse(a["arms"]["bm25"]["budgets"]["512"]["whole"])
        self.assertTrue(a["arms"]["endpoint_rrf"]["budgets"]["512"]["whole"])
        self.assertFalse(probe.audit(row, None)["arms"]["endpoint_rrf"]["budgets"]["512"]["whole"])


if __name__ == "__main__":
    unittest.main()
