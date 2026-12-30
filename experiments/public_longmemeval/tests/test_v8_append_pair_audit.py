import unittest

from experiments.public_longmemeval import v8_append_pair_audit as audit


class AppendPairAuditTests(unittest.TestCase):
    def test_unresolved_not_repair_or_regression(self):
        r = audit.paired([("unresolved","yes"), ("yes","unresolved"),
                          ("no","yes"), ("yes","no"), ("no","no")])
        self.assertEqual((r["repairs"], r["regressions"], r["unresolved_pairs"]), (1,1,2))
        self.assertEqual(r["delta_bounds_pp"], [-20.0,20.0])
        self.assertNotIn("paired_question_bootstrap_95_pp", r)

    def test_one_sided_unknown_has_asymmetric_bounds(self):
        r = audit.paired([("unresolved","yes"), ("no","yes")])
        self.assertEqual(r["delta_bounds_pp"], [50.0,100.0])
        self.assertEqual(r["repairs"], 1)

    def test_resolved_pairs_bootstrap(self):
        r = audit.paired([("no","yes")]*3 + [("yes","yes")])
        self.assertEqual(r["resolved_only_mcnemar_p"], .25)
        self.assertEqual(r["delta_bounds_pp"], [75.0,75.0])
        self.assertIn("paired_question_bootstrap_95_pp", r)

    def test_supported_state_uses_unknown_and_known_failure(self):
        row = dict(abstain=False, arms={"control":dict(strict="yes", views={
            "full":{"verdict":"yes"}, "cited":{"verdict":"unresolved"}})})
        self.assertEqual(audit.supported_state(row,"control"), "unresolved")
        row["arms"]["control"]["views"]["full"]["verdict"] = "no"
        self.assertEqual(audit.supported_state(row,"control"), "no")

    def test_order_and_membership_separate(self):
        for same, a, b, expected in [(True,0,0,"identical"), (False,0,0,"order_only"),
                                      (False,1,2,"membership_changed")]:
            self.assertEqual(audit.pack_group(dict(same_packet=same,append_only=a,direct_only=b)),expected)

    def test_incomplete_and_duplicate_input_rejected(self):
        with self.assertRaises(ValueError):
            audit.read_shard([],0,[])
        key = "case-"+"a"*24
        line = '2026-12-30T00:00:00Z APPEND_REAL_VERDICT {"case_id":"'+key+'"}'
        with self.assertRaises(ValueError):
            audit.rows(audit.markers([line,line]),"APPEND_REAL_VERDICT")


    @staticmethod
    def receipt_row(*, abstain=False, same=True, status="hypothesis", verdict="yes", ms=5):
        row = dict(abstain=abstain, arms={})
        for i, name in enumerate(audit.ARMS):
            usage = dict(calls=1, input=100, output=10, ms=ms + (0 if same else i))
            view = None if status != "hypothesis" else {"verdict": verdict}
            row["arms"][name] = dict(proposal_status=status, strict=verdict,
                views={"full": view, "cited": view}, reader_usage=usage,
                logical_reader_usage=dict(calls=1,input=100,output=10),
                prompt_sha256=("a" if same or i == 0 else "b") * 64)
        n = 1 if same else 2
        row["physical_reader"] = dict(calls=n,input=100*n,output=10*n)
        return row

    def test_cost_sharing_and_reader_only_quantiles(self):
        rows = [self.receipt_row(ms=2), self.receipt_row(same=False, ms=10)]
        m = audit.reader_metrics(rows, "guided")
        self.assertEqual(m["logical_reader_usage"], dict(calls=2,input=200,output=20))
        self.assertEqual(m["reader_only_latency_ms"], dict(n=2,p50=2,p95=11))
        self.assertEqual(m["all_cohort_reader_tokens_per_supported_answerable_bounds"], [110,110])
        shared = audit.physical_reader_metrics(rows)
        self.assertEqual(shared["physical"]["calls"], 3)
        self.assertEqual(shared["logical"]["calls"], 4)
        self.assertEqual(shared["shared_savings"]["input"], 100)

    def test_unknown_cost_bounds_and_refusal_separate(self):
        rows = [self.receipt_row(verdict="unresolved"),
                self.receipt_row(abstain=True),
                self.receipt_row(status="abstain", verdict="no")]
        m = audit.reader_metrics(rows, "control")
        self.assertEqual((m["wrong_refusal"], m["wrong_answer_on_refusal"]), (1,1))
        self.assertEqual(m["supported_answerable_unresolved"], 1)
        self.assertEqual(m["all_cohort_reader_tokens_per_supported_answerable_bounds"], [330,None])

    def test_physical_receipt_mismatch_rejected(self):
        r = self.receipt_row()
        r["physical_reader"]["calls"] = 2
        with self.assertRaises(ValueError):
            audit.physical_reader_metrics([r])
        r = self.receipt_row()
        r["arms"]["guided"]["reader_usage"]["ms"] += 1
        with self.assertRaises(ValueError):
            audit.physical_reader_metrics([r])



    def test_failure_partition_separates_coverage_and_reader_status(self):
        rows = [self.receipt_row(), self.receipt_row(status="invalid", verdict="no"),
                self.receipt_row(status="abstain", verdict="no"),
                self.receipt_row(verdict="no"), self.receipt_row(abstain=True)]
        for row, (ranked, packed) in zip(rows, [(2,2),(2,2),(2,1),(1,1),(0,0)]):
            row["required"] = 2 if not row["abstain"] else 0
            for arm in audit.ARMS:
                a = row["arms"][arm]
                a.update(ranked_hits=ranked, packed_hits=packed)
        for arm in audit.ARMS:
            rows[1]["arms"][arm]["logical_reader_usage"]["output"] = 64
        p = audit.failure_partition(rows)
        g = p["by_arm"]["control"]
        self.assertEqual((g["whole"]["n"], g["whole"]["strict_yes"],
                          g["whole"]["status_invalid"], g["whole"]["invalid_at_output_cap"]),
                         (2,1,1,1))
        self.assertEqual(g["packing_gap"]["status_abstain"], 1)
        self.assertEqual(g["candidate_gap"]["hypothesis_wrong"], 1)
        self.assertEqual(p["both_complete_both_wrong"], {"invalid/invalid":1})
        self.assertFalse(p["output_cap_is_finish_reason"])


if __name__ == "__main__":
    unittest.main()
