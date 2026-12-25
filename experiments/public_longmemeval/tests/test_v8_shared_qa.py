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
