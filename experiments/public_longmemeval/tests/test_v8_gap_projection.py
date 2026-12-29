import unittest
from experiments.public_longmemeval.v8_gap_projection import project_decision, project_relations


def relation(s=(), c=(), u=(), i=()):
    return [dict(id="p", relations=dict(support=s, counter=c, uncertain=u, irrelevant=i))]


class GapProjectionTests(unittest.TestCase):
    def test_candidate_not_delivered(self):
        out = project_relations(relation(s=("b",), i=("a",)), ("a", "b"), ("a", "b"), ("a",))
        self.assertEqual(out["premises"][0]["action"], "repack")
        self.assertFalse(out["may_stop"])
        self.assertEqual(out["budget_status"], "not_evaluated")

    def test_unreviewed_is_not_missing(self):
        rows = relation(i=("a",))
        self.assertEqual(project_relations(rows, ("a", "b"), ("a",), ("a",))["premises"][0]["action"], "review_more")
        self.assertEqual(project_relations(rows, ("a",), ("a",), ("a",))["premises"][0]["action"], "search")

    def test_counter_not_silently_removed(self):
        out = project_relations(relation(s=("a",), c=("b",)), ("a", "b"), ("a", "b"), ("a",))
        self.assertEqual(out["premises"][0]["action"], "resolve_conflict")
        self.assertEqual(out["premises"][0]["counter"], ["b"])

    def test_support_is_not_semantic_proof(self):
        out = project_relations(relation(s=("a",)), ("a",), ("a",), ("a",))
        self.assertEqual(out["premises"][0]["action"], "verify")
        self.assertFalse(out["entailment_verified"])
        self.assertFalse(out["delivery_authorized"])

    def test_invalid_is_execution_failure(self):
        for status in ("invalid", "no_plan", "answer_over_budget", "over_budget_or_scope"):
            out = project_decision({"review_status": status}, ("a",))
            self.assertEqual(out["premises"], [])
            self.assertEqual(out["execution_status"], status)
            self.assertFalse(out["may_stop"])

    def test_scope_and_coverage_drift(self):
        with self.assertRaises(ValueError):
            project_relations(relation(s=("b",)), ("a",), ("a",), ("a",))
        with self.assertRaises(ValueError):
            project_relations(relation(s=("a",)), ("a",), ("a",), ("b",))


if __name__ == "__main__":
    unittest.main()
