"""Structural contracts, not actual semantic accuracy or QA evidence."""
from types import SimpleNamespace
import unittest

from experiments.public_longmemeval import v8_active_qa as qa
from experiments.public_longmemeval import v8_premise_shadow as shadow
from experiments.public_longmemeval import v8_protected_exchange as exchange


class TestProtectedExchange(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="case", question="Compare Alice and Bob",
                      question_date="2024-06-02T00:00:00+00:00")
        self.pool = {k: SimpleNamespace(source_id=k, occurred_at="2024-05-01",
                       text=t) for k,t in (
            ("a", "Alice has blue"), ("b", "unrelated " * 20),
            ("c", "Bob has red"), ("d", "Bob no longer has red"))}
        self.ranked = tuple(self.pool)
        self.plan = shadow.plan(self.q["question"], self.q["question_date"],
            lambda _: [dict(id="p1", subject="Alice", attribute="color", qualifiers="-"),
                       dict(id="p2", subject="Bob", attribute="color", qualifiers="-")])
        self.count = len
        self.limit = self.cost(("a","b"))
        self.assertGreater(self.cost(("a","b","c")), self.limit)

    def cost(self, keys):
        return self.count(qa.prompt(qa.ANSWER,self.q,[self.pool[k] for k in keys]))

    def request(self):
        return exchange.prepare(self.q,self.pool,self.ranked,self.count,self.limit,self.plan)

    def report(self, req, *, conflict=False, unknown=False, mixed=False):
        rows = []
        for p in req["premises"]:
            spans = []
            for s in req["sources"]:
                k = s["id"]
                relation = ("support" if (p["id"],k) in (("p1","a"),("p2","c"))
                            else "counter" if conflict and (p["id"],k)==("p2","d")
                            else "uncertain" if unknown and k=="b" else "irrelevant")
                spans.append(dict(source=k, revision=s["revision"], start=0, end=1,
                                  quote=s["text"][:1], relation=relation))
                if mixed and k=="b" and p["id"]=="p1":
                    spans.append(dict(source=k, revision=s["revision"], start=1,end=2,
                                      quote=s["text"][1:2],relation="support"))
            rows.append(dict(id=p["id"], relations=spans))
        return dict(request_sha256=shadow.fingerprint(req), premises=rows)

    def run_exchange(self, req, report):
        return exchange.exchange(self.q,self.pool,self.ranked,self.count,
                                 self.limit,self.plan,req,report)

    def test_irrelevant_exchange_preserves_anchor(self):
        req = self.request()
        out = self.run_exchange(req,self.report(req))
        self.assertEqual(out["control"], ("a","b"))
        self.assertEqual(out["packet"], ("a","c"))
        self.assertLessEqual(out["packet_tokens"],self.limit)
        self.assertEqual(out["unresolved"], [])
        self.assertFalse(out["delivery_authorized"])
        self.assertFalse(out["entailment_verified"])

    def test_conflict_cannot_be_hidden(self):
        req = self.request()
        out = self.run_exchange(req,self.report(req,conflict=True))
        self.assertIn("d",out["packet"])
        self.assertIn("p2",out["unresolved"])
        self.assertIn("a",out["packet"])

    def test_uncertain_or_mixed_source_never_evicted(self):
        req = self.request()
        for opts in (dict(unknown=True),dict(mixed=True)):
            out = self.run_exchange(req,self.report(req,**opts))
            self.assertEqual(out["packet"],("a","b"))

    def test_source_revision_and_review_coverage(self):
        req = self.request()
        report = self.report(req)
        report["premises"][0]["relations"].pop()
        with self.assertRaises(ValueError):
            self.run_exchange(req,report)
        report = self.report(req)
        self.pool["a"].text = "Alice has green"
        with self.assertRaises(ValueError):
            self.run_exchange(req,report)

    def test_budget_and_counter_not_silently_truncated(self):
        # A long known counter cannot be replaced by a convenient support.
        self.pool["d"].text = "Bob no longer has red " * 30
        req = self.request()
        out = self.run_exchange(req,self.report(req,conflict=True))
        self.assertNotIn("c",out["packet"])
        self.assertIn("d",out["unpacked_counter"])
        self.assertIn("p2",out["unresolved"])
        self.assertLessEqual(out["packet_tokens"],self.limit)
        self.assertLessEqual(out["trials"],exchange.MAX_TRIALS)

    def test_template_over_budget_before_review(self):
        with self.assertRaisesRegex(ValueError, "question template over budget"):
            exchange.prepare(self.q,self.pool,self.ranked,self.count,1,self.plan)

    def test_bound_reader_count_and_partial_review_window(self):
        for i in range(25):
            key = f"extra-{i}"
            self.pool[key] = SimpleNamespace(source_id=key,occurred_at="2024-05-01",
                                             text="unrelated " * 40)
        self.ranked = tuple(self.pool)
        req = self.request()
        report = self.report(req)
        out = self.run_exchange(req,report)
        self.assertEqual(out["reviewed_sources"],24)
        self.assertEqual(out["unreviewed_sources"],5)
        self.assertFalse(out["delivery_authorized"])
        self.assertEqual(req["baseline_tokens"],self.cost(("a","b")))
        with self.assertRaisesRegex(ValueError, "exchange request drift"):
            exchange.exchange(self.q,self.pool,self.ranked,lambda p: len(p)+1,
                              self.limit,self.plan,req,report)
