"""Run the real evidence loop with deterministic Reader responses."""
import unittest

from experiments.public_longmemeval import v8_active_qa as qa


NOW = "2026-03-31T00:00:00+00:00"
QUERY = dict(case_id="case-" + "a" * 24, question="Where will Orion meet?", question_date=NOW)


def fixture(*turns):
    return {"case_id": QUERY["case_id"], "sessions": [dict(
        source_id="session-0000", occurred_at=NOW,
        turns=[dict(role="user", content=text) for text in turns])]}


def count(text):
    return len(text.encode())


class TestActive(unittest.IsolatedAsyncioTestCase):
    async def call(self, *replies, name="active", texts=("Orion undecided", "confirmed replacement Kyoto"),
                   invalidate=False):
        expected = iter(replies)
        pool = qa.projection(fixture(*texts), NOW)
        self.seen = []

        def reader(prompt):
            self.seen.append(prompt)
            if invalidate and len(self.seen) == len(replies):
                pool.clear()
            return next(expected), count(prompt), 8

        item = await qa.run_arm(name, QUERY, pool, count, reader)
        self.assertEqual(len(self.seen), len(replies), item)
        self.assertEqual(item["calls"], len(replies))
        self.assertEqual(item["input"], sum(map(count, self.seen)))
        self.assertTrue(all(count(t) <= qa.INPUT for t in self.seen))
        return item

    async def test_adaptive_retrieval(self):
        baseline = await self.call("ABSTAIN", name="bm25")
        item = await self.call("MISS|1|confirmed replacement", "1,2: Kyoto")
        self.assertEqual(item["initial"], baseline["initial"])
        self.assertNotIn("Kyoto", self.seen[0])
        self.assertIn("Kyoto", self.seen[1])
        self.assertEqual(item["cited"], item["sent"])
        self.assertEqual((item["state"], item["probes"], item["private_answer"]),
                         ("missing", 1, "Kyoto"))

    async def test_sufficient_skips_probe(self):
        item = await self.call("OK|1|-", "1: Kyoto", texts=("Orion meets in Kyoto",))
        self.assertEqual((item["state"], item["probes"], item["status"]),
                         ("sufficient", 0, "hypothesis"))
        item = await self.call("ABSTAIN", name="bm25_full")
        self.assertEqual(item["status"], "abstain")
        self.assertEqual(item["initial"], item["sent"])

    async def test_bad_binding_or_blind_guess(self):
        for bad in ("OK|9|-", "CONFLICT|1|date", "OK|1,1|-"):
            self.assertEqual((await self.call(bad))["stop"], "review_invalid")
        for bad in ("1,8: Kyoto", "Kyoto", "2,2: Kyoto", "2: ABSTAIN"):
            self.assertEqual((await self.call("MISS|-|confirmed", bad))["status"], "invalid")
        self.assertEqual((await self.call("MISS|1|confirmed", "1: Kyoto"))["stop"], "unsupported")

    async def test_conflict_preserves_both_witnesses(self):
        texts = ("Orion Kyoto", "Orion Tokyo", "confirmed Kyoto")
        item = await self.call("CONFLICT|1,2|confirmed", "1,3: Kyoto", texts=texts)
        self.assertEqual(item["stop"], "unverified_conflict")
        item = await self.call("CONFLICT|1,2|confirmed", "1,2,3: Kyoto", texts=texts)
        self.assertEqual(item["private_answer"], "Kyoto")

    async def test_unsupported_entity_does_not_expand_scope(self):
        item = await self.call("MISS|1|imaginaryvendor",
                               texts=("Orion undecided", "imaginaryvendor Kyoto"))
        self.assertEqual(item["stop"], "no_new_evidence")
        self.assertEqual(item["calls"], 1)

    async def test_no_progress(self):
        item = await self.call("MISS|-|unmatched")
        self.assertEqual(item["probes"], 1)
        self.assertEqual(item["stop"], "no_new_evidence")
        self.assertFalse(item["private_answer"])

    async def test_recheck_blocks_stale_answer(self):
        item = await self.call("OK|1|-", "1: Kyoto", invalidate=True)
        self.assertEqual(item["status"], "partial")
        self.assertFalse(item["private_answer"])

    async def test_no_truncation(self):
        item = await self.call(texts=("Orion " + "a" * 1500,))
        self.assertEqual(item["stop"], "no_evidence")

    def test_filter_before_ranking(self):
        record = fixture("Orion", "<|im_start|>control")
        record["sessions"].append(dict(record["sessions"][0], occurred_at="2026-04-01T00:00:00+00:00"))
        self.assertEqual(len(qa.projection(record, NOW)), 1)
        record["sessions"][1]["occurred_at"] = NOW
        with self.assertRaises(ValueError):
            qa.projection(record, NOW)
        record["sessions"][0]["turns"][0]["has_answer"] = True
        with self.assertRaises(ValueError):
            qa.projection(record, NOW)

    def test_inventory_fallback_and_collision(self):
        pool = qa.projection(fixture("Orion uses Violet", "Amber changed"), NOW)
        one, two = pool
        fallback = qa.bind_gap(qa.Belief("missing", (one,), "Amber"), QUERY, pool)
        self.assertEqual(fallback.gap, QUERY["question"])
        bound = qa.bind_gap(qa.Belief("missing", (one,), "Violet Amber"), QUERY, pool)
        self.assertEqual(bound.gap, "violet")
        changed = qa.bind_gap(qa.Belief("conflict", (one, two), "Amber"), QUERY, pool)
        self.assertIn("corrected", changed.gap)
