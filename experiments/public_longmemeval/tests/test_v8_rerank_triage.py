"""Offline contracts for the R12-O3 post-run log auditor."""
import copy
import unittest

from experiments.public_longmemeval import v8_rerank_triage as triage
from experiments.public_longmemeval import v8_retrieval_run as common


class TestRerankTriage(unittest.TestCase):
    def row(self):
        arm = dict(packet_status="ready", proposal_status="hypothesis",
                   ranked_hits=1, packed_hits=1, cited_hits=1, calls=1, input=100,
                   output=4, retrieval_ms=2, pack_ms=3, reader_ms=5, prompt_sha256="a"*64, response_sha256="b"*64,
                   verdict="no", strict_verdict="no", strict=0)
        return dict(case_id="q", abstain=False, required=1, shared_reader=True,
                    arms={n: dict(arm) for n in triage.ARMS},
                    physical_usage=dict(calls=1, input=100, output=4),
                    logical_usage=dict(calls=2, input=200, output=8))

    def test_exact_sharing_and_same_pool(self):
        row = self.row()
        logical, physical = triage.check_case(row)
        self.assertEqual(logical["calls"], 2)
        self.assertEqual(physical["calls"], 1)
        row["arms"]["reranked"]["response_sha256"] = "c"*64
        with self.assertRaises(ValueError):
            triage.check_case(row)

    def test_pool_and_status_tampering(self):
        for field, value in (("ranked_hits", 0), ("strict", 1), ("strict_verdict", "yes")):
            row = self.row()
            row["arms"]["reranked"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                triage.check_case(row)
        row = self.row()
        row["physical_usage"] = copy.deepcopy(row["logical_usage"])
        with self.assertRaises(ValueError):
            triage.check_case(row)

    def test_incomplete_log_rejected(self):
        with self.assertRaises(ValueError):
            triage.audit([], {str(i) for i in range(50)})

    def test_coverage_strip_keeps_every_nonjudge_field(self):
        row = self.row()
        covered = triage.strip_scores(row)
        self.assertNotIn("verdict", covered["arms"]["rrf"])
        self.assertEqual(covered["arms"]["rrf"]["prompt_sha256"], "a"*64)
        self.assertEqual(covered["physical_usage"], row["physical_usage"])

    def test_stage_totals_latency_and_strict_token_receipt(self):
        row = self.row()
        for arm in row["arms"].values():
            arm.update(verdict="yes", strict_verdict="yes", strict=1)
        rows = [row]
        control = common.summarize([triage.strip_scores(row)], False, names=triage.ARMS)
        result = common.summarize(rows, True, names=triage.ARMS)
        result["strict_diagnostic"] = dict(arms={n: dict(tokens_per_strict=104)
                                                   for n in triage.ARMS})
        metrics = triage.check_stage_summaries(rows, control, result)
        self.assertEqual(metrics["rrf"]["path_ms_p95"], 10)
        self.assertEqual(metrics["rrf"]["tokens_per_strict_with_all_label_citations"], 104)
        for group, key, wrong in (("counts", "ranked_hits", 2),
                                  (None, "path_ms_p95", 999),
                                  (None, "tokens_per_yes", 105)):
            bad = copy.deepcopy(result)
            target = bad["arms"]["rrf"]
            if group:
                target = target[group]
            target[key] = wrong
            with self.subTest(key=key), self.assertRaises(ValueError):
                triage.check_stage_summaries(rows, control, bad)
        bad = copy.deepcopy(result)
        bad["strict_diagnostic"]["arms"]["rrf"]["tokens_per_strict"] = 105
        with self.assertRaises(ValueError):
            triage.check_stage_summaries(rows, control, bad)
        row["arms"]["rrf"]["pack_ms"] = float("nan")
        with self.assertRaises(ValueError):
            triage.check_stage_summaries(rows, control, result)
