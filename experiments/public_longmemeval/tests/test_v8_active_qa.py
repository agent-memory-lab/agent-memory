"""Run the real evidence loop with deterministic Reader responses."""
import unittest
from unittest.mock import patch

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
                   invalidate=False, matched_policy=None):
        expected = iter(replies)
        pool = qa.projection(fixture(*texts), NOW)
        self.seen = []

        def reader(prompt):
            self.seen.append(prompt)
            if invalidate and len(self.seen) == len(replies):
                pool.clear()
            return next(expected), count(prompt), 8

        item = (await qa.run_arm(name, QUERY, pool, count, reader) if matched_policy is None
                else await qa.run_matched_arm(matched_policy, QUERY, pool, count, reader))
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

    async def test_review_only_matches_review_and_retains_initial(self):
        adaptive = await self.call("MISS|1|confirmed replacement", "1,2: Kyoto",
                                   matched_policy="adaptive")
        review = self.seen[0]
        item = await self.call("MISS|1|confirmed replacement", "1: undecided",
                               matched_policy="review_only")
        self.assertEqual(self.seen[0], review)
        self.assertEqual(item["initial"], adaptive["initial"])
        self.assertEqual(item["sent"], item["initial"])
        self.assertEqual((item["calls"], item["probes"], item["state"]), (2, 0, "missing"))
        self.assertEqual(item["proposal"]["private_answer"], "undecided")

    async def test_fixed_probe_uses_original_question_even_when_sufficient(self):
        texts = ("Orion undecided", "confirmed replacement Kyoto")
        first, second = qa.projection(fixture(*texts), NOW)
        with patch.object(qa, "bm25", side_effect=([first], [second])) as rank:
            item = await self.call("OK|1|-", "1,2: Kyoto", texts=texts,
                                   matched_policy="fixed_probe")
        self.assertEqual([c.args[0] for c in rank.call_args_list],
                         [QUERY["question"], QUERY["question"]])
        self.assertEqual(item["initial"], [first])
        self.assertEqual(item["sent"], [first, second])
        self.assertEqual((item["calls"], item["probes"], item["scanned"]), (2, 1, 3))

    async def test_fixed_no_progress_and_invalid_review_do_not_fake_calls(self):
        item = await self.call("MISS|1|confirmed replacement", matched_policy="fixed_probe")
        self.assertEqual((item["stop"], item["calls"], item["probes"]),
                         ("no_new_evidence", 1, 1))
        self.assertIsNone(item["proposal"])
        for policy in qa.MATCHED_POLICIES:
            item = await self.call("OK|9|-", "1: Kyoto", matched_policy=policy)
            self.assertEqual((item["stop"], item["calls"], item["probes"]),
                             ("review_invalid", 2, 0))
            self.assertEqual((item["state"], item["status"], item["recovery"]),
                             ("unknown", "invalid", "review_invalid"))
            self.assertEqual(item["proposal"]["private_answer"], "Kyoto")
            self.assertFalse(item["private_answer"])
            self.assertEqual(item["cited"], [])

    async def test_fixed_sufficient_no_progress_recovers_private_proposal(self):
        item = await self.call("OK|1|-", "1: Kyoto",
                               texts=("Orion meets in Kyoto",), matched_policy="fixed_probe")
        self.assertEqual((item["stop"], item["probes"], item["calls"]),
                         ("no_new_evidence", 1, 2))
        self.assertEqual(item["recovery"], "no_new_evidence")
        self.assertEqual(item["sent"], item["initial"])
        self.assertEqual(item["proposal"]["private_answer"], "Kyoto")
        self.assertEqual(item["status"], "partial")
        self.assertFalse(item["private_answer"])
        self.assertEqual(item["cited"], [])

    async def test_recovery_does_not_promote_abstention_or_invalid_answer(self):
        for raw, status in (("ABSTAIN", "abstain"), ("9: Kyoto", "invalid")):
            item = await self.call("invalid review", raw, matched_policy="adaptive")
            self.assertEqual(item["stop"], "review_invalid")
            self.assertEqual(item["proposal"]["status"], status)
            self.assertEqual(item["status"], "invalid")
            self.assertFalse(item["private_answer"])

    async def test_recovery_still_rechecks_all_read_records(self):
        item = await self.call("invalid review", "1: Kyoto", invalidate=True,
                               matched_policy="adaptive")
        self.assertEqual(item["recovery"], "review_invalid")
        self.assertIsNone(item["proposal"])
        self.assertFalse(item["private_answer"])
        item = await self.call("OK|1|-", "1: Kyoto", invalidate=True,
                               texts=("Orion meets in Kyoto",), matched_policy="fixed_probe")
        self.assertEqual(item["recovery"], "no_new_evidence")
        self.assertIsNone(item["proposal"])
        self.assertFalse(item["private_answer"])

    async def test_matched_proposal_is_separate_from_delivery(self):
        item = await self.call("MISS|1|confirmed", "1: Kyoto", matched_policy="adaptive")
        self.assertEqual(item["stop"], "unsupported")
        self.assertEqual(item["proposal"]["private_answer"], "Kyoto")
        self.assertFalse(item["private_answer"])
        self.assertEqual(item["cited"], [])
        item = await self.call("OK|1|-", "1: Kyoto", invalidate=True,
                               matched_policy="review_only")
        self.assertIsNone(item["proposal"])
        self.assertFalse(item["private_answer"])

    async def test_answer_first_direct_proposal_no_extra_model_call(self):
        pool = qa.projection(fixture("Orion meets in Kyoto"), NOW)
        prompts = []
        def reader(prompt):
            prompts.append(prompt)
            return "1: Kyoto", count(prompt), 8
        item = await qa.run_answer_first(QUERY, pool, count, reader)
        self.assertEqual(len(prompts), 1)
        self.assertIn(qa.FIRST, prompts[0])
        self.assertEqual((item["calls"], item["probes"], item["state"]), (1, 0, "unknown"))
        self.assertEqual(item["proposal"]["private_answer"], "Kyoto")
        self.assertEqual(item["status"], "partial")
        self.assertFalse(item["private_answer"])

    async def test_answer_first_explicit_gap_only_then_answer(self):
        pool = qa.projection(fixture("Orion undecided", "confirmed replacement Kyoto"), NOW)
        first, second = pool
        prompts = []
        def reader(prompt):
            prompts.append(prompt)
            raw = "MISS|1|confirmed replacement" if len(prompts) == 1 else "1,2: Kyoto"
            return raw, count(prompt), 8
        with patch.object(qa, "bm25", side_effect=([first], [second], [second])):
            item = await qa.run_answer_first(QUERY, pool, count, reader)
        self.assertEqual((item["calls"], item["probes"], item["state"]), (2, 1, "missing"))
        self.assertNotIn("Kyoto", prompts[0])
        self.assertIn("Kyoto", prompts[1])
        self.assertEqual(item["proposal"]["cited"], [first, second])
        self.assertEqual(item["status"], "partial")
        self.assertFalse(item["private_answer"])

    async def test_answer_first_invalid_or_abstain_never_probes(self):
        for raw, stop in (("9: Kyoto", "first_invalid"), ("MISS|9|date", "first_invalid"),
                          ("ABSTAIN", "proposal_abstain")):
            pool = qa.projection(fixture("Orion meets in Kyoto"), NOW)
            item = await qa.run_answer_first(QUERY, pool, count,
                                             lambda p: (raw, count(p), 8))
            self.assertEqual((item["stop"], item["calls"], item["probes"]), (stop, 1, 0))
            self.assertFalse(item["private_answer"])

    async def test_answer_first_no_progress_does_not_invent_proposal(self):
        pool = qa.projection(fixture("Orion undecided"), NOW)
        item = await qa.run_answer_first(QUERY, pool, count,
                                         lambda p: ("MISS|1|confirmed", count(p), 8))
        self.assertEqual((item["stop"], item["calls"], item["probes"]), ("no_new_evidence", 1, 1))
        self.assertIsNone(item["proposal"])

    async def test_answer_first_guard_rejects_stale_initial_proposal(self):
        pool = qa.projection(fixture("Orion meets in Kyoto"), NOW)
        def reader(prompt):
            pool.clear()
            return "1: Kyoto", count(prompt), 8
        item = await qa.run_answer_first(QUERY, pool, count, reader)
        self.assertIsNone(item["proposal"])
        self.assertFalse(item["private_answer"])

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

    def test_completion_receipt_preserves_guard_and_disambiguates_finish(self):
        events = []
        for finish, raw, expected, reason in (
            ("stop", "INVALID", "INVALID", "stop"),
            ("length", "private partial answer", "INVALID", "length"),
            ("stop", "1: Alice", "1: Alice", "stop"),
            ("other-private-status", "private text", "INVALID", "other"),
        ):
            index = len(events) + 1
            item = dict(text=raw, finish_reason=finish)
            expected_tuple = (expected, 100, qa.OUTPUT)
            self.assertEqual(qa._completion_receipt(item, 100, qa.OUTPUT, index), expected_tuple)
            self.assertEqual(qa._completion_receipt(item, 100, qa.OUTPUT, index,
                                                     events.append), expected_tuple)
            self.assertEqual(events[-1], dict(call_index=index, input=100, output=qa.OUTPUT,
                                               finish_reason=reason,
                                               adapter_discarded=finish != "stop"))
        self.assertNotIn("private", repr(events))
