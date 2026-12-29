import copy
import unittest

from experiments.public_longmemeval.v8_oracle_opportunity_audit import audit_rows, records


def fixture():
    control, pack, oracle = [], [], []
    for i in range(50):
        key = f"case-{i:024x}"
        abstain = i >= 44
        required = 0 if abstain else 2 if i < 35 else 1
        status = "refusal" if abstain else "canonical_measured"
        hits = 0 if abstain else required - int(i == 0)
        usage = dict(calls=1, input=100, output=5)
        control.append(dict(case_id=key, category="multi-session", abstain=abstain,
                            required=required, arms={"control": dict(ranked_hits=required,
                            packed_hits=hits, reader_usage=dict(input=400), strict="no",
                            supported_correct=False)}, planner_usage=usage, relation_usage=usage,
                            relation_status="invalid"))
        pack.append(dict(case_id=key, refusal=abstain, required=required, status=status,
                         candidate_hits=required, required_tokens=300, fit=[512, 1024, 2048],
                         budgets={"512": dict(control_hits=hits, control_tokens=400)}))
        if not abstain:
            oracle.append(dict(case_id=key, category="multi-session", packet_status="ready",
                               input=300, verdict="yes" if i == 0 else "no"))
    return control, pack, oracle, {r["case_id"] for r in control}


class OpportunityAuditTests(unittest.TestCase):
    def test_strata_and_overhead(self):
        result = audit_rows(*fixture())
        self.assertEqual(result["groups"]["fits_missing"]["only_oracle_yes"], 1)
        self.assertEqual(result["groups"]["fits_missing"]["extra_tokens"], 210)
        self.assertEqual(result["groups"]["packed_complete"]["ready_both_no"], 43)
        self.assertFalse(result["formal_gate"])

    def test_reject_duplicate_and_missing(self):
        c, p, o, keys = fixture()
        for changed in (p[:-1], p[:-1] + [p[0]]):
            with self.assertRaises(ValueError):
                audit_rows(c, changed, o, keys)

    def test_reject_mismatch(self):
        for field in ("candidate_hits", "required_tokens"):
            c, p, o, keys = copy.deepcopy(fixture())
            p[0][field] += 1
            with self.assertRaises(ValueError):
                audit_rows(c, p, o, keys)

    def test_marker_parser(self):
        self.assertEqual(records('prefix JOINT_PACK_CASE {"x":1}\nnoise', "JOINT_PACK_CASE"), [{"x": 1}])


if __name__ == "__main__":
    unittest.main()
