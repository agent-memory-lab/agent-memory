"""R12-K controlled retrieval/Reader contract, no real model or gold."""
from collections import Counter
import json
import unittest

from experiments.public_longmemeval import v8_retrieval_qa as k


class TestRetrievalQA(unittest.TestCase):
    def setUp(self):
        self.q = dict(case_id="test", question="Alice plans", question_date="2026-03-01T00:00:00+00:00")
        self.record = dict(case_id="test", sessions=[
            dict(source_id="a", occurred_at="2026-01-01T00:00:00+00:00",
                 turns=[dict(role="user", content="Alice plans a trip.")]),
            dict(source_id="b", occurred_at="2026-02-01T00:00:00+00:00",
                 turns=[dict(role="user", content="Travel destination is Rome.")]),
            dict(source_id="c", occurred_at="2026-04-01T00:00:00+00:00",
                 turns=[dict(role="user", content="Alice plans a future trip.")]),
        ])
        self.physical = Counter()
        self.prompts = []

    def semantic(self, question, rows, depth):
        self.assertEqual(question, self.q["question"])
        self.assertEqual({r.source_id for r in rows}, {"a.t0000", "b.t0000"})
        self.assertEqual(depth, 64)
        return ["b.t0000", "a.t0000"]

    def rerank(self, question, rows):
        self.assertEqual({r.source_id for r in rows}, {"a.t0000", "b.t0000"})
        return [r.source_id for r in reversed(rows)]

    def count(self, prompt):
        return len(prompt) // 3 + 1

    def predict(self, prompt):
        self.prompts.append(prompt)
        n = self.count(prompt)
        self.physical.update(calls=1, input=n, output=5)
        return "1: Rome", n, 5

    def test_blind_same_pool_and_matched_reader(self):
        result = k.run_case(self.q, self.record, self.count, self.predict,
                            self.physical, self.semantic, rerank=self.rerank,
                            limit=512, reverse=True)
        arms = result["arms"]
        self.assertEqual(arms["bm25"]["ranked"], ["a.t0000"])
        self.assertEqual(arms["e5"]["ranked"], ["b.t0000", "a.t0000"])
        self.assertEqual(arms["rrf"]["ranked"], ["a.t0000", "b.t0000"])
        self.assertEqual(arms["reranked"]["ranked"], ["b.t0000", "a.t0000"])
        self.assertEqual(self.physical["calls"], 4)
        self.assertEqual(result["usage"], self.physical)
        self.assertEqual(result["delivery_status"], "partial")
        for arm in arms.values():
            self.assertLessEqual(arm["prompt_tokens"], 512)
            self.assertEqual(arm["proposal"]["input"], arm["prompt_tokens"])
        bodies = [json.loads(p.split("<|im_start|>user\n")[1].split("<|im_end|>")[0])
                  for p in self.prompts]
        self.assertTrue(all(b["question"] == self.q["question"] for b in bodies))
        self.assertTrue(all("future trip" not in p for p in self.prompts))

    def test_reject_future_duplicate_and_changed_rerank_pool_before_generation(self):
        for invalid in (["c.t0000"], ["a.t0000", "a.t0000"], ["unknown"]):
            with self.assertRaises(ValueError):
                k.run_case(self.q, self.record, self.count, self.predict,
                           self.physical, lambda *args: invalid)
        with self.assertRaises(ValueError):
            k.run_case(self.q, self.record, self.count, self.predict,
                       self.physical, self.semantic, rerank=lambda *args: ["a.t0000"])
        self.assertEqual(self.physical["calls"], 0)

    def test_budget_and_receipt_fail_closed(self):
        result = k.run_case(self.q, self.record, lambda _: 257, self.predict,
                            self.physical, self.semantic, limit=256)
        self.assertTrue(all(a["packet_status"] == "over_budget" and a["proposal"] is None
                            for a in result["arms"].values()))
        self.assertEqual(self.physical["calls"], 0)
        with self.assertRaises(ValueError):
            k.run_case(self.q, self.record, self.count, self.predict,
                       self.physical, self.semantic, max_calls=2)
        self.assertEqual(self.physical["calls"], 0)
        with self.assertRaises(ValueError):
            k.run_case(self.q, self.record, self.count,
                       lambda p: ("ABSTAIN", self.count(p), 1),
                       self.physical, self.semantic)

    def test_cohort_receipts_and_independent_prompt_validation(self):
        import copy
        queries = {f"case-{i:02}": dict(self.q, case_id=f"case-{i:02}") for i in range(50)}
        corpus = {key: dict(self.record, case_id=key) for key in queries}
        seal = k.collect(queries, corpus, self.count, self.predict, self.physical,
                         self.semantic, rerank=self.rerank, limit=512)
        self.assertEqual(seal["usage"]["calls"], 200)
        self.assertEqual(seal["usage"], self.physical)
        self.assertEqual(len(k.validate_seal(seal, queries, corpus, self.count,
                                            limit=512, with_rerank=True)), 50)
        for mutation in ("packet", "prompt", "receipt", "pool", "cohort"):
            damaged = copy.deepcopy(seal)
            row = damaged["rows"][0]
            if mutation == "packet":
                row["arms"]["rrf"]["packet"].reverse()
            elif mutation == "prompt":
                row["arms"]["bm25"]["proposal"]["prompt_sha256"] = "0" * 64
            elif mutation == "receipt":
                damaged["usage"]["calls"] -= 1
            elif mutation == "pool":
                row["arms"]["reranked"]["ranked"] = ["a.t0000"]
            else:
                damaged["rows"][0]["case_id"] = damaged["rows"][1]["case_id"]
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                k.validate_seal(damaged, queries, corpus, self.count,
                                limit=512, with_rerank=True)

    def test_cohort_over_budget_is_not_a_proposal(self):
        queries = {f"case-{i:02}": dict(self.q, case_id=f"case-{i:02}") for i in range(50)}
        corpus = {key: dict(self.record, case_id=key) for key in queries}
        seal = k.collect(queries, corpus, lambda _: 257, self.predict, self.physical,
                         self.semantic, limit=256)
        self.assertEqual(seal["usage"], dict(calls=0, input=0, output=0))
        self.assertTrue(all(a["packet_status"] == "over_budget" and a["proposal"] is None
                            for row in seal["rows"] for a in row["arms"].values()))
        self.assertEqual(seal["call_limit"], 150)

    def test_relational_same_seed_and_original_adjacency(self):
        self.record["sessions"][0]["turns"].append(
            dict(role="assistant", content="Rome."))
        self.record["sessions"][1]["turns"].extend([
            dict(role="assistant", content=""),
            dict(role="assistant", content="Hidden by an intervening turn."),
        ])
        result = k.run_case(self.q, self.record, self.count, self.predict,
                            self.physical, None, relational=True)
        arms = result["arms"]
        self.assertEqual(arms["bm25"]["ranked"], arms["relational"]["ranked"])
        self.assertEqual(arms["bm25"]["packet"], ["a.t0000"])
        self.assertEqual(arms["relational"]["packet"], ["a.t0000", "a.t0001"])
        self.assertEqual(arms["relational"]["delta"],
                         dict(added=["a.t0001"], displaced=[]))
        self.assertEqual(result["usage"]["calls"], 2)
        pool = k.qa.projection(self.record, self.q["question_date"])
        # An assistant seed restores its preceding question in dialogue order.
        self.assertEqual(k.relational_pack(self.q, self.record, pool, ["a.t0001"],
                                          self.count, 1024), ("a.t0000", "a.t0001"))
        # No jump across an empty/filtered occurrence.
        self.assertEqual(k.relational_pack(self.q, self.record, pool, ["b.t0000"],
                                          self.count, 1024), ("b.t0000",))
        self.assertTrue(all("future trip" not in p for p in self.prompts))

    def test_relational_atomic_fallback_and_displacement(self):
        self.record["sessions"][0]["turns"].append(
            dict(role="assistant", content="A long related answer. " * 20))
        pool = k.qa.projection(self.record, self.q["question_date"])
        seed, other = "a.t0000", "b.t0000"
        pair = (seed, "a.t0001")
        def size(ids):
            return self.count(k.qa.prompt(k.qa.ANSWER, self.q, [pool[i] for i in ids]))
        self.assertEqual(k.relational_pack(self.q, self.record, pool, [seed, other],
                                          self.count, size((seed, other))), (seed, other))
        self.assertEqual(k.relational_pack(self.q, self.record, pool, [seed, other],
                                          self.count, size(pair)), pair)
        self.assertEqual(k.relation_delta(dict(bm25=dict(packet=[seed, other]),
                                               relational=dict(packet=list(pair)))),
                         dict(added=["a.t0001"], displaced=[other]))
        # Treat the visible projection as authoritative even if the original
        # record still carries an excluded neighbor.
        del pool["a.t0001"]
        self.assertEqual(k.relational_pack(self.q, self.record, pool, [seed],
                                          self.count, 1024), (seed,))

    def test_relational_cohort_replay_and_schema_isolation(self):
        import copy
        self.record["sessions"][0]["turns"].append(
            dict(role="assistant", content="Rome."))
        queries = {f"case-{i:02}": dict(self.q, case_id=f"case-{i:02}") for i in range(50)}
        corpus = {key: dict(self.record, case_id=key) for key in queries}
        seal = k.collect(queries, corpus, self.count, self.predict, self.physical,
                         None, relational=True)
        self.assertEqual(seal["schema"], "v8-relational-qa/1")
        self.assertEqual(seal["usage"]["calls"], 100)
        self.assertEqual(len(k.validate_seal(seal, queries, corpus, self.count,
                                            limit=1024, relational=True)), 50)
        with self.assertRaises(ValueError):
            k.validate_seal(seal, queries, corpus, self.count, limit=1024)
        for mutation in ("delta", "packet", "rank"):
            damaged = copy.deepcopy(seal)
            arm = damaged["rows"][0]["arms"]["relational"]
            if mutation == "delta":
                arm["delta"]["added"] = []
            elif mutation == "packet":
                arm["packet"].reverse()
            else:
                arm["ranked"] = ["a.t0001"]
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                k.validate_seal(damaged, queries, corpus, self.count,
                                limit=1024, relational=True)

    def test_relational_over_budget_zero_calls_and_no_semantic_ranker(self):
        result = k.run_case(self.q, self.record, lambda _: 257, self.predict,
                            self.physical, None, relational=True, limit=256)
        self.assertEqual(result["usage"]["calls"], 0)
        self.assertTrue(all(a["packet_status"] == "over_budget" and a["proposal"] is None
                            for a in result["arms"].values()))
        with self.assertRaises(ValueError):
            k.run_case(self.q, self.record, self.count, self.predict,
                       self.physical, self.semantic, relational=True)
