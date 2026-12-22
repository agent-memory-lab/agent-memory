import unittest
from experiments.public_longmemeval.v8_oracle_budget_sensitivity import (
    classify_capacity, validate, PREVIOUS_FIT, PREVIOUS_OVER,
)


class OracleBudgetSensitivityTests(unittest.TestCase):
    def make_rows(self):
        rows = []
        for key,n in [(k,256) for k in sorted(PREVIOUS_FIT)] + [(k,257) for k in sorted(PREVIOUS_OVER)] + [(f"other-{i}",None) for i in range(9)]:
            capacity = classify_capacity(n)
            eligible = capacity in ("fit512","fit1024")
            rows.append(dict(case_id=key, full_input=n, capacity=capacity,
                calls=int(eligible), input=n if eligible else 0,
                output=3 if eligible else 0, answer="", cited=0,
                status="abstain" if eligible else capacity))
        return rows, dict(calls=30,input=30*257,output=90)

    def test_exact_capacity_boundaries(self):
        expected = [(None,"unavailable"),(1,"previous_fit"),(256,"previous_fit"),
                    (257,"fit512"),(512,"fit512"),(513,"fit1024"),(1024,"fit1024"),(1025,"over1024")]
        for n,state in expected:
            self.assertEqual(classify_capacity(n),state)
        for n in (0,-1,True,256.5):
            with self.assertRaises(ValueError):
                classify_capacity(n)

    def test_unchanged_previous_cohort_and_meter(self):
        rows,usage = self.make_rows()
        validate(rows,usage)

    def test_no_rerun_of_previous_fit(self):
        rows,usage = self.make_rows()
        rows[0].update(calls=1,input=256,output=3,status="abstain")
        with self.assertRaises(ValueError):
            validate(rows,usage)

    def test_rejects_case_swap_even_if_count_unchanged(self):
        rows,usage = self.make_rows()
        rows[0]["case_id"],rows[11]["case_id"] = rows[11]["case_id"],rows[0]["case_id"]
        with self.assertRaises(ValueError):
            validate(rows,usage)

    def test_rejects_unmetered_receipt(self):
        rows,usage = self.make_rows()
        usage["output"] -= 1
        with self.assertRaises(ValueError):
            validate(rows,usage)

    def test_rejects_answer_for_blocked_case(self):
        rows,usage = self.make_rows()
        rows[-1]["answer"] = "not allowed"
        with self.assertRaises(ValueError):
            validate(rows,usage)
