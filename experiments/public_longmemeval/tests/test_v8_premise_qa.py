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
from experiments.public_longmemeval.public_retrieval import BlindSession
from experiments.public_longmemeval.tests.test_v8_active_qa import QUERY, NOW, fixture, count


class TestPremiseQA(unittest.TestCase):
    def row(self):
        plan = selection.shadow.plan("When?", "2026-01-01", lambda _: selection.parse_plan("A|date|-"))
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
            asyncio.run(selection.run_pair(query, {"a": BlindSession("a", NOW, "A")}, lambda _: 10,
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

    def test_real_guarded_reader_replay(self):
        pool = runner.qa.projection(fixture("Orion meets in Kyoto"), NOW)
        seen = []
        def reader(prompt):
            raw = "Orion|meeting place|-" if not seen else "1: Kyoto"
            if seen:
                self.assertEqual(seen, ["planner", "frozen"])
            seen.append("planner" if not seen else "answer")
            return raw, count(prompt), 8
        result = asyncio.run(selection.run_pair(QUERY, pool, count, reader,
                              freeze_plan=lambda p, r: seen.append("frozen")))
        self.assertEqual(seen, ["planner", "frozen", "answer"])
        self.assertTrue(result["shared_reader"])
        self.assertEqual(result["arms"]["guided"]["private_answer"], "Kyoto")
        self.assertEqual(runner.validate_row(result, QUERY, pool), result["physical"])
        bad = deepcopy(result)
        bad["arms"]["control"]["dispatches"][0]["prompt_sha256"] = "0"*64
        bad["arms"]["guided"] = deepcopy(bad["arms"]["control"])
        with self.assertRaises(ValueError):
            runner.validate_row(bad, QUERY, pool)

    def test_seal_rejects_journal_drift_and_missing_case(self):
        cohort = {"case-"+f"{i:024x}" for i in range(50)}
        rows = [dict(self.row(), case_id=k) for k in runner.shards.partition(cohort, 0)]
        journal = [{k: row[k] for k in ("case_id", "plan", "planner")} for row in rows]
        seal = dict(runner.PINS, shard=0, cohort_sha=runner.shards.cohort_digest(cohort),
                    rows=rows, usage=dict(calls=50, input=2750, output=225))
        self.assertEqual(runner.validate_seal(seal, journal, cohort, 0), rows)
        bad = deepcopy(journal)
        bad[0]["plan"]["plan_sha256"] = "0"*64
        with self.assertRaises(ValueError):
            runner.validate_seal(seal, bad, cohort, 0)
        with self.assertRaises(ValueError):
            runner.validate_seal(seal, journal[:-1], cohort, 0)
