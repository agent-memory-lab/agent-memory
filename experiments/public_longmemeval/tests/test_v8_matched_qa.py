"""Offline receipt and isolation regressions; no model downloads or credentials."""
from copy import deepcopy
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import asyncio
from concurrent.futures import ThreadPoolExecutor
import unittest

from experiments.public_longmemeval import v8_matched_qa as matched


def seal_fixture():
    source = "session-0000.t0000"
    delivery = dict(status="hypothesis", private_answer="Kyoto", cited=[source])
    receipt = dict(initial=[source], sent=[source], anchors=[source], state="sufficient",
                   calls=2, input=200, output=16, ms=10, retrieval_ms=1, scanned=2,
                   dispatches=[dict(stage=s, input=100, output=8, ms=2,
                                    prompt_sha256=sha256(s.encode()).hexdigest())
                               for s in ("review", "answer")],
                   stop="answered", probes=0, recovery=None, proposal=deepcopy(delivery), **delivery)
    arms = {p: dict(deepcopy(receipt), policy=p) for p in matched.POLICIES}
    fixed = arms["fixed_probe"]
    fixed.update(probes=1, stop="no_new_evidence", recovery="no_new_evidence",
                 status="partial", private_answer="", cited=[])
    rows = [dict(case_id=f"case-{i:024d}", arms=deepcopy(arms)) for i in range(50)]
    ids = {r["case_id"] for r in rows}
    return dict(matched.PINS, rows=rows, usage=dict(calls=300, input=30000, output=2400)), ids, {
        k: {source} for k in ids}


def observed_fixture():
    seal, ids, visible = seal_fixture()
    seal.update(matched.RECEIPT_PINS)
    call_index = 0
    for index, row in enumerate(seal["rows"]):
        start = index % len(matched.POLICIES)
        for policy in matched.POLICIES[start:] + matched.POLICIES[:start]:
            arm = row["arms"][policy]
            arm["physical_receipts"] = []
            for step in arm["dispatches"]:
                call_index += 1
                arm["physical_receipts"].append(dict(
                    call_index=call_index, input=step["input"], output=step["output"],
                    finish_reason="stop", adapter_discarded=False,
                    adapter_prompt_sha256=step["prompt_sha256"]))
    return seal, ids, visible


class TestIndependentReceipts(unittest.TestCase):
    def test_roundtrip_rotation_and_discard_contract(self):
        seal, ids, visible = observed_fixture()
        self.assertEqual(len(matched.validate_seal(seal, ids, visible)), 50)
        self.assertEqual(len(matched.validate_seal(
            json.loads(json.dumps(seal, sort_keys=True)), ids, visible)), 50)
        for mutate in (
            lambda s: s.update(schema=matched.PINS["schema"]),
            lambda s: s["rows"].reverse(),
            lambda s: s["rows"][0]["arms"]["adaptive"]["physical_receipts"].pop(),
            lambda s: s["rows"][1]["arms"]["adaptive"]["physical_receipts"][0].update(call_index=1),
            lambda s: s["rows"][0]["arms"]["adaptive"]["physical_receipts"][1].update(
                adapter_prompt_sha256="a" * 64),
            lambda s: s["rows"][0]["arms"]["adaptive"]["physical_receipts"][0].update(
                finish_reason="length", adapter_discarded=True),
            lambda s: s["rows"][0]["arms"]["adaptive"]["physical_receipts"][1].update(
                finish_reason="other", adapter_discarded=True),
        ):
            broken = deepcopy(seal)
            mutate(broken)
            with self.assertRaises(ValueError):
                matched.validate_seal(broken, ids, visible)
        arm = seal["rows"][0]["arms"]["adaptive"]
        arm["physical_receipts"][1].update(finish_reason="length", adapter_discarded=True)
        invalid = dict(status="invalid", private_answer="", cited=[])
        arm.update(invalid, proposal=dict(invalid), stop="invalid")
        matched.validate_seal(seal, ids, visible)

    def test_same_size_wrong_prompt_aborts_before_second_dispatch(self):
        queries = {f"case-{i:024d}": dict(case_id=f"case-{i:024d}", question_date="date")
                   for i in range(50)}
        meter, receipts = Counter(), []

        def predict(prompt):
            meter.update(calls=1, input=100, output=8)
            receipts.append(dict(call_index=meter["calls"], input=100, output=8,
                                 finish_reason="stop", adapter_discarded=False,
                                 adapter_prompt_sha256=sha256(b"wrong").hexdigest()))
            return "OK|1|-", 100, 8

        async def run_arm(policy, query, pool, count, dispatch):
            dispatch("actual")
            dispatch("must not execute")
            self.fail("mismatched adapter prompt accepted")

        with (patch.object(matched.qa, "projection", return_value={}),
              patch.object(matched.qa, "run_matched_arm", side_effect=run_arm)):
            with self.assertRaises(ValueError):
                asyncio.run(matched.collect(queries, dict(queries), len, predict,
                                            meter, receipts=receipts))
        self.assertEqual(meter["calls"], 1)


class TestMatchedSeal(unittest.TestCase):
    def test_exact_cohort_receipts_and_recovery(self):
        seal, ids, visible = seal_fixture()
        self.assertEqual(len(matched.validate_seal(seal, ids, visible)), 50)
        self.assertEqual(seal["rows"][0]["arms"]["fixed_probe"]["proposal"]["private_answer"], "Kyoto")
        self.assertFalse(seal["rows"][0]["arms"]["fixed_probe"]["private_answer"])

    def test_rejects_receipt_policy_and_visibility_drift(self):
        for mutate in (
            lambda s: s["usage"].update(calls=299),
            lambda s: s["rows"][0]["arms"]["adaptive"]["dispatches"][0].update(input=99),
            lambda s: s["rows"][0]["arms"]["review_only"].update(probes=1),
            lambda s: s["rows"][0]["arms"]["adaptive"].update(initial=["future"]),
            lambda s: s["rows"][0]["arms"]["adaptive"]["proposal"].update(cited=["future"]),
            lambda s: s["rows"][0]["arms"]["fixed_probe"].update(
                status="hypothesis", private_answer="Kyoto", cited=["session-0000.t0000"]),
            lambda s: s["rows"][0].update(case_id=s["rows"][1]["case_id"]),
            lambda s: s.update(schema="v8-active-qa/1"),
        ):
            seal, ids, visible = seal_fixture()
            mutate(seal)
            with self.assertRaises(ValueError):
                matched.validate_seal(seal, ids, visible)

    def test_equal_length_different_review_prompt_is_rejected(self):
        seal, ids, visible = seal_fixture()
        seal["rows"][0]["arms"]["adaptive"]["dispatches"][0]["prompt_sha256"] = "a" * 64
        with self.assertRaises(ValueError):
            matched.validate_seal(seal, ids, visible)

    def test_missing_or_malformed_prompt_receipt_is_rejected(self):
        for value in (None, "0" * 63, "g" * 64, 42):
            seal, ids, visible = seal_fixture()
            receipt = seal["rows"][0]["arms"]["adaptive"]["dispatches"][1]
            if value is None:
                del receipt["prompt_sha256"]
            else:
                receipt["prompt_sha256"] = value
            with self.assertRaises(ValueError):
                matched.validate_seal(seal, ids, visible)

    def test_digest_and_exclusive_cohort(self):
        seal, ids, visible = seal_fixture()
        with TemporaryDirectory() as root:
            path = Path(root) / "predictions.json"
            raw = json.dumps(seal).encode()
            path.write_bytes(raw)
            digest = sha256(raw).hexdigest()
            self.assertEqual(matched.read_seal(path, digest, ids, visible)["usage"]["calls"], 300)
            with self.assertRaises(ValueError):
                matched.read_seal(path, digest, ids - {next(iter(ids))}, visible)
            path.write_bytes(raw + b" ")
            with self.assertRaises(ValueError):
                matched.read_seal(path, digest, ids, visible)

class TestMatchedReservation(unittest.TestCase):
    def test_existing_prediction_stops_before_model_load(self):
        with TemporaryDirectory() as root:
            output = Path(root) / "predictions.json"
            output.write_bytes(b"existing")
            with patch.object(matched.qa, "dev_inputs", return_value=({}, {})), \
                 patch.object(matched.qa, "load_model") as loader:
                with self.assertRaises(FileExistsError):
                    asyncio.run(matched.main(Path(root), Path(root), output))
                loader.assert_not_called()
            self.assertEqual(output.read_bytes(), b"existing")

    def test_failed_attempt_cannot_dispatch_again(self):
        with TemporaryDirectory() as root:
            output = Path(root) / "predictions.json"
            with patch.object(matched.qa, "dev_inputs", return_value=({}, {})), \
                 patch.object(matched.qa, "load_model", side_effect=RuntimeError("failed")) as loader:
                with self.assertRaises(RuntimeError):
                    asyncio.run(matched.main(Path(root), Path(root), output))
                with self.assertRaises(FileExistsError):
                    asyncio.run(matched.main(Path(root), Path(root), output))
                loader.assert_called_once()
            self.assertTrue(output.with_name(output.name + ".attempted").exists())
            self.assertFalse(output.exists())

    def test_concurrent_claim_has_exactly_one_winner(self):
        with TemporaryDirectory() as root:
            output = Path(root) / "predictions.json"
            def claim(_):
                try:
                    matched.reserve_output(output)
                    return True
                except FileExistsError:
                    return False
            with ThreadPoolExecutor(max_workers=8) as pool:
                self.assertEqual(sum(pool.map(claim, range(16))), 1)
