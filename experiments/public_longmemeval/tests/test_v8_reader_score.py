"""Offline independent score regressions; no dataset or model downloads."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from experiments.public_longmemeval import v8_reader_blind as driver
from experiments.public_longmemeval import v8_reader_score as score


class TestReaderScore(unittest.TestCase):
    def setUp(self):
        self.data = [dict(question_id=f"q{i}" + ("_abs" if i >= 44 else ""),
                          question_type="test", question="When?", answer="Friday")
                     for i in range(50)]
        self.keys = ["case-" + score.original.stable(g["question_id"])[:24] for g in self.data]
        self.cohort = set(self.keys)
        rows = []
        for i, key in enumerate(self.keys):
            packet = ["a", "b"] if i < 49 else []
            arms = {}
            if packet:
                for name, digit in (("direct", "a"), ("guided", "b")):
                    value = "Friday" if i != 0 or name == "direct" else "Monday"
                    status = "abstain" if i >= 44 else "hypothesis"
                    arms[name] = dict(status=status, private_answer=value if status == "hypothesis" else "",
                                      cited=packet if status == "hypothesis" else [],
                                      calls=1, input=100, output=4, ms=10,
                                      prompt_sha256=digit * 64, response_sha256="c" * 64)
            rows.append(dict(case_id=key, packet=packet, arms=arms, delivery_status="partial",
                             status="ready" if packet else "no_evidence", retrieval_ms=1))
        self.seal = dict(driver.PINS, rows=rows, usage=dict(calls=98, input=9800, output=392))
        self.calls = []

    def labelled(self, g):
        i = self.data.index(g)
        return ({"a", "b"} if i < 35 else {"a"}), 0

    def judge(self, row, axis):
        self.calls.append((row, axis))
        return row[3] in ("Friday", "ABSTAIN"), "valid"

    def run_score(self, seal, judge=None, bad_digest=False):
        with TemporaryDirectory() as d:
            raw = json.dumps(seal).encode()
            path = Path(d) / "predictions"
            path.write_bytes(raw)
            with patch.object(score.original, "_visible", return_value={"a", "b"}), \
                 patch.object(score.original, "labelled_turn_ids", side_effect=self.labelled):
                return score.evaluate(path, "0" * 64 if bad_digest else sha256(raw).hexdigest(),
                                      self.cohort, self.data, judge)

    def test_pair_cache_skip_and_redaction(self):
        rows, usage = self.run_score(self.seal, self.judge)
        self.assertEqual(len(self.calls), 50)
        self.assertEqual(usage["calls"], 98)
        self.assertEqual(rows[-1]["arms"]["guided"]["proposal_verdict"], "no_delivery")
        self.assertEqual(rows[-1]["arms"]["guided"]["proposal_status"], "absent")
        self.assertNotIn("Friday", json.dumps(rows))
        self.assertNotIn("Monday", json.dumps(rows))
        summary = score.summarize(rows, True)
        self.assertEqual(summary["arms"]["direct"]["counts"]["yes"], 49)
        self.assertEqual(summary["arms"]["guided"]["counts"]["yes"], 48)
        self.assertEqual(summary["arms"]["guided"]["reader_latency_n"], 49)
        self.assertEqual(summary["paired_proposals"]["all"]["full_delta_bounds_pp"], [-2.0, -2.0])
        self.assertIsNone(summary["qa_accuracy"])

    def test_invalid_late_row_or_digest_prevents_any_judge_call(self):
        bad = deepcopy(self.seal)
        bad["rows"][-2]["packet"] = ["outside"]
        for seal, digest in ((bad, False), (self.seal, True)):
            with self.assertRaises(ValueError):
                self.run_score(seal, self.judge, bad_digest=digest)
            self.assertEqual(self.calls, [])

    def test_coverage_and_unresolved_remain_distinct(self):
        rows, _ = self.run_score(self.seal)
        self.assertNotIn("proposal_verdict", rows[0]["arms"]["direct"])
        self.assertNotIn("paired_proposals", score.summarize(rows, False))
        rows, _ = self.run_score(self.seal, lambda *_: (None, "invalid"))
        summary = score.summarize(rows, True)
        self.assertEqual(summary["arms"]["guided"]["counts"]["unresolved"], 49)
        self.assertEqual(summary["arms"]["guided"]["counts"]["no_delivery"], 1)
        self.assertEqual(summary["paired_proposals"]["all"]["full_delta_bounds_pp"], [-98.0, 98.0])
