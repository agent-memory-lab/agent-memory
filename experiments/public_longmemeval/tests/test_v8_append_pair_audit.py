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


if __name__ == "__main__":
    unittest.main()
