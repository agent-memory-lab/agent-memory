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


class AccumulatedReviewTests(unittest.TestCase):
    def setUp(self):
        from types import SimpleNamespace
        from experiments.public_longmemeval import v8_active_qa as qa
        from experiments.public_longmemeval import v8_premise_shadow as shadow
        from experiments.public_longmemeval import v8_protected_exchange as exchange
        self.q = dict(case_id="case", question="Compare Alice and Bob",
                      question_date="2024-06-02T00:00:00+00:00")
        self.pool = {k: SimpleNamespace(source_id=k, occurred_at="2024-05-01", text=t)
                     for k, t in (("a", "Alice has blue"), ("b", "unrelated " * 20),
                                  ("c", "Bob has red"), ("d", "Bob no longer has red"))}
        self.ranked = tuple(self.pool)
        self.plan = shadow.plan(self.q["question"], self.q["question_date"],
            lambda _: [dict(id="p1", subject="Alice", attribute="color", qualifiers="-"),
                       dict(id="p2", subject="Bob", attribute="color", qualifiers="-")])
        self.limit = len(qa.prompt(qa.ANSWER, self.q, [self.pool[k] for k in ("a", "b")]))
        self.req = exchange.prepare(self.q, self.pool, self.ranked, len, self.limit, self.plan)

    def batch(self, ids, raw):
        from experiments.public_longmemeval import v8_protected_review as review
        scoped = dict(self.req, sources=[s for s in self.req["sources"] if s["id"] in ids])
        return scoped, review.decode(scoped, raw)

    def repack(self, batches):
        from experiments.public_longmemeval.v8_gap_projection import repack_reviewed
        return repack_reviewed(self.q, self.pool, self.ranked, len, self.limit,
                               self.plan, self.req, batches)

    def test_disjoint_reviews_equal_full_review(self):
        from experiments.public_longmemeval.v8_gap_projection import merge_review_reports
        first = self.batch(("a", "b"), "1:SI\n2:II")
        second = self.batch(("c", "d"), "1:IS\n2:II")
        full = self.batch(self.ranked, "1:SI\n2:II\n3:IS\n4:II")
        self.assertEqual(merge_review_reports(self.req, (second, first)), full)
        out = self.repack((first, second))
        self.assertEqual(out["exchange"]["packet"], ("a", "c"))
        self.assertEqual(out["exchange"], self.repack((full,))["exchange"])
        self.assertLessEqual(out["exchange"]["packet_tokens"], self.limit)
        self.assertEqual(out["new_model_calls"], 0)
        self.assertFalse(out["delivery_authorized"])
        self.assertFalse(out["projection"]["may_stop"])

    def test_partial_union_keeps_unreviewed_original(self):
        out = self.repack((self.batch(("a",), "1:SI"),
                           self.batch(("c",), "1:IS")))
        self.assertIn("b", out["exchange"]["protected"])
        self.assertEqual(out["exchange"]["packet"], ("a", "b"))
        self.assertEqual(out["projection"]["unreviewed_candidates"], 2)

    def test_later_counter_is_not_lost(self):
        out = self.repack((self.batch(("a", "b", "c"), "1:SI\n2:II\n3:IS"),
                           self.batch(("d",), "1:IC")))
        self.assertIn("p2", out["exchange"]["unresolved"])
        self.assertEqual(out["projection"]["premises"][1]["action"], "resolve_conflict")
        self.assertIn("d", out["projection"]["premises"][1]["counter"])
        self.assertFalse(out["entailment_verified"])

    def test_overlap_scope_and_source_revision_rejected(self):
        from copy import deepcopy
        from experiments.public_longmemeval.v8_gap_projection import merge_review_reports
        one = self.batch(("a",), "1:SI")
        with self.assertRaises(ValueError):
            merge_review_reports(self.req, (one, one))
        changed = deepcopy(one)
        changed[0]["question"] = "different question"
        with self.assertRaises(ValueError):
            merge_review_reports(self.req, (changed,))
        self.pool["a"].text = "Alice has green"
        with self.assertRaisesRegex(ValueError, "exchange request drift"):
            self.repack((one,))

    def pair_fixture(self):
        # Both irrelevant originals fit; a complementary long fact needs
        # their combined capacity, not just the capacity of either one.
        self.pool["b"].text = "irrelevant " * 10
        self.pool["d"].text = "unrelated " * 11
        self.pool["c"].text = "Bob has red " * 15
        self.ranked = ("a", "b", "d", "c")
        from experiments.public_longmemeval import v8_active_qa as qa
        from experiments.public_longmemeval import v8_protected_exchange as exchange
        cost = lambda keys: len(qa.prompt(qa.ANSWER, self.q, [self.pool[k] for k in keys]))
        self.limit = cost(("a", "b", "d"))
        self.assertLessEqual(cost(("a", "c")), self.limit)
        self.assertGreater(cost(("a", "b", "c")), self.limit)
        self.assertGreater(cost(("a", "d", "c")), self.limit)
        self.req = exchange.prepare(self.q, self.pool, self.ranked, len, self.limit, self.plan)
        self.assertEqual(self.req["baseline"], ["a", "b", "d"])

    def test_pair_exchange_after_single_drop_stalls(self):
        from experiments.public_longmemeval.v8_gap_projection import repack_reviewed
        from experiments.public_longmemeval import v8_protected_exchange as exchange
        self.pair_fixture()
        batches = (self.batch(("a", "b"), "1:SI\n2:II"),
                   self.batch(("d", "c"), "1:II\n2:IS"))
        old = self.repack(batches)
        self.assertEqual(old["exchange"]["packet"], ("a", "b", "d"))
        out = repack_reviewed(self.q, self.pool, self.ranked, len, self.limit,
                              self.plan, self.req, batches, max_drop=2)
        self.assertEqual(out["exchange"]["packet"], ("a", "c"))
        self.assertEqual(out["exchange"]["removed"], ["b", "d"])
        self.assertLessEqual(out["exchange"]["packet_tokens"], self.limit)
        self.assertLessEqual(out["exchange"]["trials"], exchange.MAX_TRIALS)
        self.assertFalse(out["projection"]["may_stop"])
        self.assertFalse(out["delivery_authorized"])

    def test_pair_exchange_cannot_remove_unreviewed_or_uncertain(self):
        from experiments.public_longmemeval.v8_gap_projection import repack_reviewed
        self.pair_fixture()
        for batches in (
                (self.batch(("a", "b", "c"), "1:SI\n2:II\n3:IS"),),
                (self.batch(self.ranked, "1:SI\n2:II\n3:UI\n4:IS"),)):
            out = repack_reviewed(self.q, self.pool, self.ranked, len, self.limit,
                                  self.plan, self.req, batches, max_drop=2)
            self.assertEqual(out["exchange"]["packet"], ("a", "b", "d"))
            self.assertIn("d", out["exchange"]["protected"])
        with self.assertRaisesRegex(ValueError, "unsupported exchange drop width"):
            repack_reviewed(self.q, self.pool, self.ranked, len, self.limit,
                            self.plan, self.req, batches, max_drop=3)


if __name__ == "__main__":
    unittest.main()
