"""R12-F blind paired proposal seal regression; no model downloads."""
import unittest
from contextlib import redirect_stdout
from io import StringIO
from copy import deepcopy
from collections import Counter
from hashlib import sha256
from unittest.mock import patch

from experiments.public_longmemeval import v8_active_qa as qa
from experiments.public_longmemeval import v8_answer_first_qa as af
from experiments.public_longmemeval import v8_answer_first_score as score


def fixture():
    source = "session-0000.t0000"
    receipt = dict(stage="answer", input=100, output=8, ms=2,
                   prompt_sha256="a"*64, body_sha256="b"*64)
    answer = dict(status="hypothesis", private_answer="Kyoto", cited=[source])
    baseline = dict(initial=[source], sent=[source], anchors=[], state="baseline",
                    calls=1, input=100, output=8, ms=10, retrieval_ms=1,
                    scanned=1, probes=0, stop="answered", dispatches=[receipt], **answer)
    first = dict(deepcopy(baseline), policy="answer_first", state="unknown",
                 stop="proposal_only", status="partial", private_answer="", cited=[],
                 proposal=deepcopy(answer))
    first["dispatches"][0].update(stage="first", prompt_sha256="c"*64)
    rows = [dict(case_id=f"case-{i:024d}", arms=dict(bm25=deepcopy(baseline),
                                                   answer_first=deepcopy(first))) for i in range(50)]
    ids = {r["case_id"] for r in rows}
    return dict(af.PINS, rows=rows, usage=dict(calls=100, input=10000, output=800)), ids, {k:{source} for k in ids}


class TestAnswerFirstSeal(unittest.TestCase):
    def test_paired_packet_ignores_only_system_instruction(self):
        q = dict(question="Where?", question_date="2026-03-01T00:00:00+00:00")
        a = qa.prompt(qa.ANSWER, q, ())
        b = qa.prompt(qa.FIRST, q, ())
        self.assertNotEqual(af.digest(a), af.digest(b))
        self.assertEqual(af.body_digest(a), af.body_digest(b))
        self.assertNotEqual(af.body_digest(a), af.body_digest(b.replace("Where?", "When?")))
        seal, ids, visible = fixture()
        self.assertEqual(len(af.validate_seal(seal, ids, visible)), 50)

    def test_rejects_packet_drift_delivery_and_false_receipts(self):
        for mutate in (
            lambda s: s["rows"][0]["arms"]["answer_first"]["dispatches"][0].update(body_sha256="f"*64),
            lambda s: s["rows"][0]["arms"]["answer_first"].update(status="hypothesis", private_answer="Kyoto",
                                                                  cited=["session-0000.t0000"]),
            lambda s: s["rows"][0]["arms"]["answer_first"]["proposal"].update(cited=["future"]),
            lambda s: s["rows"][0]["arms"]["answer_first"].update(probes=1),
            lambda s: s["usage"].update(calls=101),
            lambda s: s["rows"][0].update(case_id=s["rows"][1]["case_id"]),
        ):
            seal, ids, visible = fixture()
            mutate(seal)
            with self.assertRaises(ValueError):
                af.validate_seal(seal, ids, visible)

    def test_summary_does_not_promote_private_proposal(self):
        a = dict(calls=1, input=100, output=8, probes=0, ms=10, retrieval_ms=1,
                 initial_complete=1, sent_complete=1, proposal_status="hypothesis",
                 proposal_verdict="yes", proposal_cited_complete=1, delivery_status="partial")
        result = score.summarize([dict(abstain=False, arms=dict(bm25=dict(a, proposal_verdict="no",
                                                                        delivery_status="hypothesis"),
                                                              answer_first=a))], True)
        self.assertFalse(result["formal_gate"])
        self.assertIsNone(result["qa_accuracy"])
        self.assertEqual(result["arms"]["answer_first"]["counts"]["delivery_partial"], 1)
        self.assertEqual(result["paired_proposals"]["full_delta_bounds_pp"], [100, 100])


class TestAnswerFirstCollect(unittest.IsolatedAsyncioTestCase):
    def cases(self):
        now = "2026-03-31T00:00:00+00:00"
        keys = [f"case-{i:024d}" for i in range(50)]
        queries = {k: dict(case_id=k, question="Where will Orion meet?", question_date=now)
                   for k in keys}
        corpus = {k: dict(case_id=k, sessions=[dict(source_id="session-0000",
                    occurred_at=now, turns=[dict(role="user", content="Orion meets in Kyoto")])])
                  for k in keys}
        return queries, corpus

    async def test_real_collect_path_without_model(self):
        queries, corpus = self.cases()
        physical = Counter()
        seen = []
        def count(prompt):
            return len(prompt.encode())
        def reader(prompt):
            seen.append(prompt)
            inp = count(prompt)
            physical.update(calls=1, input=inp, output=8)
            return "1: Kyoto", inp, 8
        with redirect_stdout(StringIO()):
            seal, visible = await af.collect(queries, corpus, count, reader, physical)
        self.assertEqual(len(seen), 100)
        self.assertEqual(seal["usage"], dict(physical))
        self.assertEqual(len(af.validate_seal(seal, set(queries), visible)), 50)
        for row in seal["rows"]:
            self.assertEqual(row["arms"]["bm25"]["private_answer"], "Kyoto")
            self.assertEqual(row["arms"]["answer_first"]["proposal"]["private_answer"], "Kyoto")
            self.assertEqual(row["arms"]["answer_first"]["status"], "partial")

    async def test_bad_physical_receipt_stops_before_next_question(self):
        queries, corpus = self.cases()
        physical = Counter()
        seen = []
        def count(prompt):
            return len(prompt.encode())
        def reader(prompt):
            seen.append(prompt)
            return "1: Kyoto", count(prompt), 8  # intentionally missing physical debit
        with redirect_stdout(StringIO()), self.assertRaises((ValueError, RuntimeError)):
            await af.collect(queries, corpus, count, reader, physical)
        self.assertEqual(len(seen), 1)
