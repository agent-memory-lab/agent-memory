"""Paired score validation on synthetic events only, with no model or dataset."""
import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from experiments.public_longmemeval import v8_active_score as score


KEY = "session-0000.t0000"
SECOND = "session-0000.t0001"


def cohort():
    rows, gold = [], []
    for i in range(50):
        abstain = i >= 44
        qid = str(i) + ("_abs" if abstain else "")
        turns = [{"role": "user", "content": "private data", "has_answer": not abstain},
                 {"role": "assistant", "content": "private data", "has_answer": i < 35}]
        gold.append(dict(question_id=qid, question_type="multi-session", question="private input",
                         question_date="2026/03/03 12:00", answer="secret output",
                         haystack_dates=["2026/03/02 12:00"], haystack_sessions=[turns]))
        arms = {}
        for name in score.ARMS:
            active = name == "active"
            sent = [KEY] if name == "bm25" else [KEY, SECOND]
            stages = ["review", "answer"] if active else ["answer"]
            dispatches = [dict(stage=k, input=12, output=4, ms=.5) for k in stages]
            arms[name] = dict(calls=len(stages), ms=2.0, input=12 * len(stages), output=4 * len(stages),
                              probes=int(active), anchors=[KEY] if active else [], dispatches=dispatches, scanned=2, retrieval_ms=.1,
                              initial=[KEY] if active else sent, sent=sent,
                              state="missing" if active else "baseline", stop="private code",
                              status="abstain" if abstain else "hypothesis", cited=[] if abstain else sent,
                              private_answer="" if abstain else "Secret  output")
        rows.append(dict(case_id="case-" + score.stable(qid)[:24], arms=arms))
    seal = dict(schema="v8-active-qa/1", dataset=score.DATASET_SHA256,
                usage=dict(calls=200, input=2400, output=800), rows=rows, **score.PINS)
    return seal, {r["case_id"] for r in rows}, gold


class ActiveScoring(unittest.TestCase):
    def test_independent_counts_and_no_private_output(self):
        report, _, _ = score.validate(*cohort())
        self.assertNotIn("private", json.dumps(report))
        self.assertNotIn("secret", json.dumps(report).lower())
        summary = score.summarize(report, False)
        self.assertIsNone(summary["qa_accuracy"])
        self.assertFalse(summary["formal_gate"])
        self.assertEqual(summary["arms"]["active"]["counts"]["sent_hits"], 79)
        self.assertEqual(summary["arms"]["bm25"]["counts"]["literal"], 44)
        self.assertEqual(summary["paired_active_minus_bm25"]["sent"]["gains"], 35)
        self.assertEqual(summary["paired_active_minus_bm25_full"]["sent"]["delta_pp"], 0)
        self.assertNotIn("yes", summary["paired_active_minus_bm25"])

    def test_invalid_cohort_and_receipts(self):
        for field, value in (("probes", 2), ("calls", True), ("ms", float("nan")),
                             ("initial", [SECOND]), ("status", "unknown"), ("cited", [KEY, KEY]),
                             ("private_answer", ""), ("sent", [KEY]), ("input", 1025), ("anchors", [SECOND]), ("dispatches", [])):
            with self.subTest(field=field), self.assertRaises(ValueError):
                pred, ids, data = cohort()
                pred["rows"][0]["arms"]["active"][field] = value
                score.validate(pred, ids, data)
        pred, ids, data = cohort()
        pred["usage"]["output"] += 1
        with self.assertRaises(ValueError):
            score.validate(pred, ids, data)
        pred["rows"][0]["case_id"] = "off_split"
        with self.assertRaisesRegex(ValueError, "off-split"):
            score.validate(pred, ids, data)

    def test_reject_future_and_digest_drift(self):
        pred, ids, data = cohort()
        data[0]["haystack_dates"][0] = "2026/03/04 12:00"
        with self.assertRaisesRegex(ValueError, "future"):
            score.validate(pred, ids, data)
        with TemporaryDirectory() as d:
            f = Path(d) / "sealed"
            f.write_bytes(b"{}")
            digest = sha256(f.read_bytes()).hexdigest()
            self.assertEqual(score._sealed(f, digest), {})
            f.write_bytes(b"[]")
            with self.assertRaises(ValueError):
                score._sealed(f, digest)

    def test_judge_reuse_unresolved_and_non_delivery(self):
        pred, _, data = cohort()
        pair = pred["rows"][0]["arms"]
        calls = []

        def classify(row, axis):
            calls.append(axis)
            return True, "valid"

        self.assertEqual(set(score.judge(pair, data[0], classify).values()), {"yes"})
        self.assertEqual(calls, ["official"])
        pair["active"].update(status="partial", private_answer="", cited=[])
        verdicts = score.judge(pair, data[0], lambda *_: (None, "limit"))
        self.assertEqual(verdicts, {"bm25": "unresolved", "bm25_full": "unresolved",
                                   "active": "no_delivery"})

    def test_direction_preserves_regressions(self):
        result = score.paired([1, -1, -1, 0])
        self.assertEqual((result["gains"], result["losses"], result["delta_pp"]), (1, 2, -25))
        self.assertIsNone(score.paired([]))
