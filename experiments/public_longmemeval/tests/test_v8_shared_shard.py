"""Sharded protocol validation with no dataset or model downloads."""
from collections import Counter
from copy import deepcopy
import unittest

from experiments.public_longmemeval import v8_shared_shard as shard
from experiments.public_longmemeval import v8_shared_qa as shared
from experiments.public_longmemeval import v8_matched_score as scorer
from experiments.public_longmemeval.tests.test_v8_shared_qa import shared_fixture


def part(index):
    full, cohort, visible = shared_fixture()
    selected = shard.partition(cohort, index)
    by_key = {r["case_id"]: r for r in full["rows"]}
    rows = [by_key[k] for k in selected]
    usage, logical = Counter(), Counter()
    for row in rows:
        usage.update(shared.row_physical(row))
        for arm in row["arms"].values():
            logical.update({k: arm[k] for k in shared.matched.METERS})
    seal = dict(shard.PINS, shard=index, cohort_sha=shard.cohort_digest(cohort),
                rows=rows, usage=shared.usage(usage), logical_usage=shared.usage(logical))
    return seal, cohort, {k: visible[k] for k in selected}


class TestSharedShard(unittest.TestCase):
    def test_exact_disjoint_cohort_and_usage(self):
        a, ids, va = part(0)
        b, _, vb = part(1)
        self.assertEqual(len(shard.validate_seal(a, ids, 0, va)), 25)
        self.assertEqual(len(shard.validate_seal(b, ids, 1, vb)), 25)
        self.assertFalse(set(va) & set(vb))
        self.assertEqual(set(va) | set(vb), ids)
        self.assertEqual(a["usage"]["calls"] + b["usage"]["calls"], 200)
        with self.assertRaises(ValueError):
            shared.validate_seal(a, ids)

    def test_reject_cross_shard_missing_or_tampered_receipts(self):
        a, ids, va = part(0)
        b, _, _ = part(1)
        for change in (
            lambda s: s.update(shard=1),
            lambda s: s.update(cohort_sha="0" * 64),
            lambda s: s["rows"].pop(),
            lambda s: s["rows"].__setitem__(0, b["rows"][0]),
            lambda s: s["usage"].update(calls=101),
            lambda s: s["logical_usage"].update(calls=149),
            lambda s: s["rows"][0]["arms"]["adaptive"].update(review_response_sha256="0" * 64),
        ):
            seal = deepcopy(a)
            change(seal)
            with self.assertRaises(ValueError):
                shard.validate_seal(seal, ids, 0, va)

    def test_versioned_physical_receipts_reject_missing_duplicate_or_wrong_owner(self):
        a, ids, va = part(0)
        a.update(shard.RECEIPT_PINS)
        offset = 0
        for row in a["rows"]:
            raw = [dict(call_index=offset + i + 1, input=100, output=8,
                        finish_reason="stop", adapter_discarded=False)
                   for i in range(4)]
            row["physical_receipts"] = shared.bind_receipts(row, raw, offset)
            offset += len(raw)
        self.assertEqual(len(shard.validate_seal(a, ids, 0, va)), 25)
        for change in (
            lambda s: s["rows"][0].pop("physical_receipts"),
            lambda s: s["rows"][0]["physical_receipts"].pop(),
            lambda s: s["rows"][1]["physical_receipts"][0].update(call_index=1),
            lambda s: s["rows"][0]["physical_receipts"][0].update(owner="adaptive"),
            lambda s: s["rows"][0]["physical_receipts"][0].update(consumers=["review_only"]),
            lambda s: s["rows"][0]["physical_receipts"][1].update(input=99),
            lambda s: s["rows"][0]["physical_receipts"][1].update(prompt_sha256="0" * 64),
            lambda s: s["rows"][0]["physical_receipts"][1].update(finish_reason="length"),
            lambda s: s.update(schema=shard.PINS["schema"]),
        ):
            seal = deepcopy(a)
            change(seal)
            with self.assertRaises(ValueError):
                shard.validate_seal(seal, ids, 0, va)

    def test_input_bound_schema_rejects_missing_digest_and_downgrade(self):
        a, ids, va = part(0)
        a.update(shard.INPUT_RECEIPT_PINS)
        offset = 0
        for row in a["rows"]:
            raw = [dict(call_index=offset + i + 1, input=100, output=8,
                        finish_reason="stop", adapter_discarded=False)
                   for i in range(4)]
            legacy = shared.bind_receipts(row, raw, offset)
            for receipt, dispatch in zip(raw, legacy):
                receipt["adapter_prompt_sha256"] = dispatch["prompt_sha256"]
            row["physical_receipts"] = shared.bind_receipts(
                row, raw, offset, independent_prompt=True)
            offset += len(raw)
        self.assertEqual(len(shard.validate_seal(a, ids, 0, va)), 25)
        for change in (
            lambda s: s["rows"][0]["physical_receipts"][0].pop("adapter_prompt_sha256"),
            lambda s: s["rows"][0]["physical_receipts"][0].update(adapter_prompt_sha256="0" * 64),
            lambda s: s.update(schema=shard.RECEIPT_PINS["schema"]),
        ):
            seal = deepcopy(a)
            change(seal)
            with self.assertRaises(ValueError):
                shard.validate_seal(seal, ids, 0, va)

    def test_report_requires_both_shards(self):
        _, ids, _ = part(0)
        ordered = sorted(ids)
        rows = [dict(case_id=k, abstain=i >= 44, required=2 if i < 35 else int(i < 44),
                     arms={p: {} for p in shared.matched.POLICIES})
                for i, k in enumerate(ordered)]
        parts = {s: rows[s::2] for s in range(2)}
        self.assertEqual(shard.combine_diagnostics(parts, ids), rows)
        with self.assertRaises(ValueError):
            shard.combine_diagnostics({0: parts[0]}, ids)
        with self.assertRaises(ValueError):
            shard.combine_diagnostics({0: parts[0], 1: parts[0]}, ids)

    def test_judge_budget_is_a_hard_shard_limit(self):
        meter = Counter()
        def factory():
            def classify(row, axis):
                meter.update(calls=1, input=1, output=1)
                return True, "valid"
            return classify, meter
        judge = scorer.JudgeMeter(factory, limit=shard.JUDGE_LIMIT)
        for _ in range(75):
            self.assertEqual(judge(None, "official"), (True, "valid"))
        with self.assertRaises(ValueError):
            judge(None, "official")
        self.assertEqual(judge.ledger()["calls"], 75)
