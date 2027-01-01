"""Offline tests for frozen R12-F log audit; synthetic records are not QA."""
import json
import unittest
from copy import deepcopy

from experiments.public_longmemeval import v8_answer_first_score as score
from experiments.public_longmemeval import v8_answer_first_triage as triage


def fixture():
    rows = []
    for i in range(50):
        abstain = i >= 44
        a = dict(calls=1, input=100, output=8, probes=0, ms=10, retrieval_ms=1,
                 state="baseline", initial_complete=int(not abstain),
                 sent_complete=int(not abstain), proposal_cited_complete=int(not abstain),
                 proposal_status="abstain" if abstain else "hypothesis",
                 delivery_status="abstain" if abstain else "hypothesis", proposal_verdict="yes")
        b = dict(a, state="unknown", delivery_status="partial",
                 proposal_verdict="no" if i == 0 else "unresolved" if i == 1 else "yes")
        rows.append(dict(case_id=f"case-{i:024d}", category="fixture", abstain=abstain,
                         required=0 if abstain else 2 if i < 35 else 1,
                         arms=dict(bm25=a, answer_first=b)))
    return rows


def log(rows):
    coverage = [dict(r, arms={name: {k: v for k, v in a.items() if k != "proposal_verdict"}
                              for name, a in r["arms"].items()}) for r in rows]
    common = dict(prediction_sha="a"*64, dataset=triage.active.DATASET_SHA256,
                  reader_usage=dict(calls=100, input=10000, output=800))
    control = dict(score.summarize(coverage, False), **common, judge_usage=None)
    result = dict(score.summarize(rows, True), **common, judge_usage=dict(requested=50))
    return ["ANSWER_FIRST_" + kind + " " + json.dumps(x)
            for kind, records in (("COVERAGE", coverage), ("CONTROL", [control]),
                                  ("VERDICT", rows), ("RESULT", [result]))
            for x in records]


class TestAnswerFirstTriage(unittest.TestCase):
    def test_paired_strata_and_unresolved_bounds(self):
        rows = fixture()
        ids = {r["case_id"] for r in rows}
        out = triage.audit(log(rows), ids)
        self.assertFalse(out["formal_gate"])
        group = out["strata"]["all"]
        self.assertEqual(group["changed"]["regression"], [rows[0]["case_id"]])
        self.assertEqual(group["changed"]["unresolved"], [rows[1]["case_id"]])
        self.assertEqual(group["paired"]["full_delta_bounds_pp"], [-4, -2])
        self.assertEqual(out["strata"]["refusal"]["n"], 6)

    def test_partial_or_mixed_runs_and_fake_totals_fail(self):
        rows = fixture()
        ids = {r["case_id"] for r in rows}
        lines = log(rows)
        self.assertFalse(triage.audit(lines[:51], ids, True)["judged"])
        with self.assertRaises(ValueError):
            triage.audit(lines[:51], ids)
        for ix, field, value in ((51, "category", "different"), (101, "prediction_sha", "b"*64),
                                 (101, "reader_usage", dict(calls=99, input=10000, output=800))):
            bad = deepcopy(lines)
            prefix, payload = bad[ix].split(" ", 1)
            item = json.loads(payload)
            item[field] = value
            bad[ix] = prefix + " " + json.dumps(item)
            with self.assertRaises(ValueError):
                triage.audit(bad, ids)
