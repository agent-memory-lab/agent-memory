"""N3c private seal and matched usage regression."""
import asyncio
from copy import deepcopy
from hashlib import sha256
import tempfile
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from experiments.public_longmemeval import v8_premise_qa as runner
from experiments.public_longmemeval import v8_premise_selection as selection


class TestPremiseQA(unittest.TestCase):
    def row(self):
        plan = dict(plan_sha256="a"*64)
        rec = dict(calls=1, input=10, output=5, ms=1, status="valid", prompt_sha256="b"*64)
        arm = dict(initial=["a"], sent=["a"], cited=["a"], private_answer="Friday",
                   state="baseline", probes=0, status="hypothesis", calls=1, input=100,
                   output=4, dispatches=[dict(stage="answer", input=100, output=4,
                                              prompt_sha256="c"*64)])
        return dict(case_id="case-"+"a"*24, plan=plan, planner=rec,
                    arms=dict(control=arm, guided=deepcopy(arm)), shared_reader=True,
                    physical=dict(calls=2, input=110, output=9),
                    logical={k: dict(calls=2, input=110, output=9) for k in runner.ARMS},
                    formal_gate=False, delivery_authorized=False)

    def test_shared_meter_and_drift(self):
        row = self.row()
        self.assertEqual(runner.validate_row(row), row["physical"])
        for field in ("physical", "logical", "shared_reader"):
            bad = deepcopy(row)
            bad[field] = None
            with self.subTest(field=field), self.assertRaises((ValueError, TypeError)):
                runner.validate_row(bad)
        bad = deepcopy(row)
        bad["arms"]["guided"]["private_answer"] = "Monday"
        with self.assertRaises(ValueError):
            runner.validate_row(bad)

    def test_plan_journal_must_precede_answer(self):
        query = dict(question="When?", question_date="2026-01-01", case_id="dev")
        seen = []
        async def answer(*args, **kwargs):
            self.assertEqual(seen, ["frozen"])
            return dict(calls=1, input=10, output=2)
        with patch.object(selection.qa, "bm25", return_value=["a"]), \
             patch.object(selection.qa, "pack", return_value=("a",)), \
             patch.object(selection.qa, "run_arm", new_callable=AsyncMock, side_effect=answer):
            asyncio.run(selection.run_pair(query, {}, lambda _: 10,
                lambda _: ("A|date|-", 10, 2), freeze_plan=lambda p, r: seen.append("frozen")))
        self.assertEqual(seen, ["frozen"])

    def test_private_exclusive_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "seal.json"
            runner.private_write(path, b"{}")
            self.assertEqual(sha256(path.read_bytes()).hexdigest(), sha256(b"{}").hexdigest())
            with self.assertRaises(FileExistsError):
                runner.private_write(path, b"changed")
            self.assertEqual(path.read_bytes(), b"{}")
