"""Offline contract checks, not semantic model measurements."""
import unittest

from experiments.public_longmemeval import v8_premise_verifier_probe as probe


class TestVerifierProbe(unittest.TestCase):
    def test_exact_contrast_and_no_expected_fields(self):
        cases = probe.authored_cases()
        self.assertEqual(len(cases), probe.MAX_CALLS)
        self.assertEqual(len({c[0] for c in cases}), len(cases))
        for case in cases:
            req = probe.request(case)
            self.assertNotIn("expected", req)
            self.assertNotIn("expected", probe.messages(req)[1]["content"])
        a, b = map(probe.request, cases[:2])
        self.assertEqual(a["premises"], b["premises"])
        self.assertEqual(a["answer"], b["answer"])
        self.assertNotEqual(a["sources"], b["sources"])

    def test_bound_witness_and_no_authority(self):
        req = probe.request(probe.authored_cases()[0])
        state, cited, report = probe.parse(req, "SUPPORTED|1")
        self.assertEqual((state, cited), ("supported", ("1",)))
        self.assertFalse(report["entailment_verified"])
        self.assertFalse(report["delivery_authorized"])
        for bad in ("SUPPORTED|2", "SUPPORTED|1,1", "MISSING|1", "CONFLICT|-",
                    "SUPPORTED|1\nextra", "<think>SUPPORTED|1"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                probe.parse(req, bad)

    def test_conflict_and_missing_preserved(self):
        req = probe.request(probe.authored_cases()[5])
        self.assertEqual(probe.parse(req, "CONFLICT|2")[2]["counts"]["conflict"], 1)
        self.assertFalse(probe.parse(req, "MISSING|-")[2]["all_planned_supported"])
        self.assertFalse(probe.parse(req, "UNKNOWN|-")[2]["all_planned_supported"])


if __name__ == "__main__":
    unittest.main()
