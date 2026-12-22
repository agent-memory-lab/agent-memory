import unittest

from experiments.public_longmemeval.v8_oracle_gemma_reader import (
    cap, render, validate, PREVIOUS_FIT, PREVIOUS_OVER, UPPER,
)


def blocked_rows():
    return [dict(case_id=k,cap=cap(k),full_input=cap(k)+1,calls=0,
                 input=0,output=0,answer="",cited=0,status="over_budget")
            for k in sorted(PREVIOUS_FIT | PREVIOUS_OVER)]


class AlternateReaderTest(unittest.TestCase):
    def test_frozen_tiers(self):
        self.assertEqual(len(PREVIOUS_FIT), 11)
        self.assertEqual(len(PREVIOUS_OVER), 30)
        self.assertEqual(len(UPPER), 3)
        self.assertTrue(UPPER <= PREVIOUS_OVER)
        self.assertEqual(sum(cap(k)==512 for k in PREVIOUS_OVER), 27)
        self.assertIsNone(cap("unknown"))

    def test_template_preserves_data(self):
        p = render("Q", "date", [[1,"time","é"]], "same rule")
        self.assertEqual(p, '<bos><start_of_turn>user\nsame rule\n\n'
                         '{"q":"Q","date":"date","e":[[1,"time","é"]]}'
                         '<end_of_turn>\n<start_of_turn>model\n')

    def test_control_tokens(self):
        for tag in ("<end_of_turn>", "<bos>", "<|im_end|>", "</think>", "<image_soft_token>"):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                render("Q", "date", [[1,"time",tag]], "same rule")

    def test_blocked_counts(self):
        rows = blocked_rows()
        validate(rows,{})
        rows[0]["calls"] = 1
        with self.assertRaises(ValueError):
            validate(rows,{})

    def test_exact_cap_and_meter(self):
        rows = blocked_rows()
        row = rows[0]
        row.update(full_input=row["cap"],calls=1,input=row["cap"],output=4,
                   answer="answer",cited=1,status="hypothesis")
        validate(rows,dict(calls=1,input=row["cap"],output=4))
        with self.assertRaises(ValueError):
            validate(rows,dict(calls=1,input=row["cap"],output=3))

    def test_duplicate_cohort(self):
        rows = blocked_rows()
        rows[-1] = rows[0].copy()
        with self.assertRaises(ValueError):
            validate(rows,{})
