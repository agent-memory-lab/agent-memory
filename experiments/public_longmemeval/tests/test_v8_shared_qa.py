"""Exercise the actual guarded loop and distinct shared seal without inference."""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import unittest
from unittest.mock import patch

from experiments.public_longmemeval import v8_shared_qa as shared
from experiments.public_longmemeval import v8_matched_qa as matched
from experiments.public_longmemeval import v8_active_qa as qa
from experiments.public_longmemeval.tests.test_v8_active_qa import QUERY, NOW, fixture, count
from experiments.public_longmemeval.tests.test_v8_matched_qa import seal_fixture


def shared_fixture():
    old, ids, visible = seal_fixture()
    digest = sha256(b"OK|1|-").hexdigest()
    for row in old["rows"]:
        for arm in row["arms"].values():
            arm["review_response_sha256"] = digest
        row["review"] = dict(owner="review_only", response_sha256=digest,
                             dispatch=deepcopy(row["arms"]["review_only"]["dispatches"][0]))
    seal = dict(shared.PINS, rows=old["rows"], logical_usage=old["usage"],
                usage=dict(calls=200, input=20000, output=1600))
    return seal, ids, visible


class TestSharedReview(unittest.IsolatedAsyncioTestCase):
    async def test_real_loop_shares_review_not_answers_or_delivery(self):
        pool = qa.projection(fixture("Orion meets in Kyoto"), NOW)
        meter, prompts = Counter(), []

        def predict(text):
            prompts.append(text)
            raw = "OK|1|-" if text.startswith(shared.REVIEW_PREFIX) else "1: Kyoto"
            meter.update(calls=1, input=count(text), output=8)
            return raw, count(text), 8

        row = await shared.run_case(QUERY, pool, count, predict, meter, order=1)
        self.assertEqual(len(prompts), 4)
        self.assertEqual(sum(p.startswith(shared.REVIEW_PREFIX) for p in prompts), 1)
        self.assertEqual(sum(a["calls"] for a in row["arms"].values()), 6)
        self.assertEqual(row["review"]["owner"], "fixed_probe")
        self.assertEqual(row["arms"]["fixed_probe"]["status"], "partial")
        self.assertEqual(row["arms"]["fixed_probe"]["proposal"]["private_answer"], "Kyoto")
        self.assertEqual(row["arms"]["adaptive"]["status"], "hypothesis")
        self.assertEqual(shared.row_physical(row), dict(meter))
        await shared.run_case(QUERY, pool, count, predict, meter)
        self.assertEqual(meter["calls"], 8)  # No cache reuse across case executions.

    async def test_observed_shared_review_discard_is_not_three_physical_calls(self):
        pool = qa.projection(fixture("Orion meets in Kyoto"), NOW)
        meter, receipts = Counter(), []

        def predict(text):
            review = text.startswith(shared.REVIEW_PREFIX)
            meter.update(calls=1, input=count(text), output=8)
            return qa._completion_receipt(
                dict(text="OK|1|-" if review else "1: Kyoto",
                     finish_reason="length" if review else "stop"),
                count(text), 8, meter["calls"], receipts.append)

        row = await shared.run_case(QUERY, pool, count, predict, meter,
                                    order=1, receipts=receipts)
        physical = row["physical_receipts"]
        self.assertEqual(len(physical), meter["calls"])
        self.assertEqual(len(physical), 4)
        self.assertEqual([x["stage"] for x in physical], ["review"] + ["answer"] * 3)
        self.assertEqual(physical[0]["owner"], "fixed_probe")
        self.assertEqual(physical[0]["consumers"], list(matched.POLICIES))
        self.assertTrue(physical[0]["adapter_discarded"])
        self.assertTrue(all(a["recovery"] == "review_invalid"
                            for a in row["arms"].values()))
        self.assertTrue(all(a["status"] not in ("hypothesis", "abstain")
                            for a in row["arms"].values()))
        shared.validate_receipt_rows([row], observed=True)
        diagnostic = shared.receipt_diagnostic(row)
        self.assertNotIn("prompt_sha256", str(diagnostic))
        self.assertNotIn("Kyoto", str(diagnostic))

    async def test_independent_prompt_receipt_rejects_equal_usage_wrong_input(self):
        pool = qa.projection(fixture("Orion meets in Kyoto"), NOW)
        for wrong in (False, True):
            meter, receipts = Counter(), []

            def predict(text):
                raw = "OK|1|-" if text.startswith(shared.REVIEW_PREFIX) else "1: Kyoto"
                meter.update(calls=1, input=count(text), output=8)
                actual = ("X" + text[1:]) if wrong else text
                return qa._completion_receipt(
                    dict(text=raw, finish_reason="stop"), count(text), 8,
                    meter["calls"], receipts.append,
                    prompt_sha256=sha256(actual.encode()).hexdigest())

            if wrong:
                with self.assertRaises(ValueError):
                    await shared.run_case(QUERY, pool, count, predict, meter,
                                          receipts=receipts, independent_prompt=True)
            else:
                row = await shared.run_case(QUERY, pool, count, predict, meter,
                                            receipts=receipts, independent_prompt=True)
                shared.validate_receipt_rows([row], observed=True, independent_prompt=True)
                self.assertTrue(all(r["adapter_prompt_sha256"] == r["prompt_sha256"]
                                    for r in row["physical_receipts"]))
                self.assertNotIn("sha256", str(shared.receipt_diagnostic(row)))

    async def test_missing_adapter_receipt_fails_closed(self):
        pool = qa.projection(fixture("Orion meets in Kyoto"), NOW)
        meter = Counter()

        def predict(text):
            meter.update(calls=1, input=count(text), output=8)
            return ("OK|1|-" if text.startswith(shared.REVIEW_PREFIX) else "1: Kyoto",
                    count(text), 8)

        with self.assertRaises(ValueError):
            await shared.run_case(QUERY, pool, count, predict, meter, receipts=[])

    async def test_review_prompt_drift_fails_before_second_physical_review(self):
        pool = qa.projection(fixture("Orion meets in Kyoto"), NOW)
        meter = Counter()
        original = qa.run_matched_arm
        arms = []

        def predict(text):
            meter.update(calls=1, input=count(text), output=8)
            return ("OK|1|-" if text.startswith(shared.REVIEW_PREFIX) else "1: Kyoto",
                    count(text), 8)

        async def change_after_first(*args):
            if arms:
                pool.update(qa.projection(fixture("Orion meets in Tokyo"), NOW))
            arms.append(args[0])
            return await original(*args)

        with patch.object(qa, "run_matched_arm", side_effect=change_after_first):
            with self.assertRaises((ValueError, RuntimeError)):
                await shared.run_case(QUERY, pool, count, predict, meter)
        self.assertEqual(meter["calls"], 2)

    def test_seal_keeps_physical_and_logical_ledgers_distinct(self):
        seal, ids, visible = shared_fixture()
        self.assertEqual(len(shared.validate_seal(seal, ids, visible)), 50)
        with self.assertRaises(ValueError):
            matched.validate_seal(seal, ids, visible)
        for change in (
            lambda s: s["usage"].update(calls=300),
            lambda s: s["logical_usage"].update(calls=200),
            lambda s: s["rows"][0]["arms"]["adaptive"].update(review_response_sha256="0" * 64),
            lambda s: s["rows"][0]["review"]["dispatch"].update(input=99),
            lambda s: s["rows"][0]["arms"]["adaptive"]["dispatches"][0].update(output=7),
        ):
            seal, ids, visible = shared_fixture()
            change(seal)
            with self.assertRaises(ValueError):
                shared.validate_seal(seal, ids, visible)
