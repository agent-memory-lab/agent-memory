"""Offline receipt and isolation regressions; no model downloads or credentials."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from experiments.public_longmemeval import v8_matched_qa as matched


def seal_fixture():
    source = "session-0000.t0000"
    delivery = dict(status="hypothesis", private_answer="Kyoto", cited=[source])
    receipt = dict(initial=[source], sent=[source], anchors=[source], state="sufficient",
                   calls=2, input=200, output=16, ms=10, retrieval_ms=1, scanned=2,
                   dispatches=[dict(stage=s, input=100, output=8, ms=2) for s in ("review", "answer")],
                   stop="answered", probes=0, recovery=None, proposal=deepcopy(delivery), **delivery)
    arms = {p: dict(deepcopy(receipt), policy=p) for p in matched.POLICIES}
    fixed = arms["fixed_probe"]
    fixed.update(probes=1, stop="no_new_evidence", recovery="no_new_evidence",
                 status="partial", private_answer="", cited=[])
    rows = [dict(case_id=f"case-{i:024d}", arms=deepcopy(arms)) for i in range(50)]
    ids = {r["case_id"] for r in rows}
    return dict(matched.PINS, rows=rows, usage=dict(calls=300, input=30000, output=2400)), ids, {
        k: {source} for k in ids}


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
