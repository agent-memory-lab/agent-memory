import unittest

from experiments.public_longmemeval import v8_source_support_triage as triage


class TriageContract(unittest.TestCase):
    def test_strict_uncertainty_bounds(self):
        def row(a,b):
            return {"arms":{"control":{"strict":a},"guided":{"strict":b}}}
        x=triage.paired([row("yes","unresolved"),row("no","yes")],"strict")
        self.assertEqual(x["delta"],0)
        self.assertEqual(x["unresolved_bounds"],[0,.5])

    def test_supported_unknown_is_not_success(self):
        def arm(full, cited):
            return dict(strict="yes",supported_correct=False,proposal_status="hypothesis",
                        views={"full":{"verdict":full},"cited":{"verdict":cited}})
        row={"arms":{"control":arm("no","yes"),"guided":arm("unresolved","yes")}}
        x=triage.paired([row],"supported")
        self.assertEqual(x["delta"],0)
        self.assertEqual(x["unresolved_bounds"],[0,1])

    def test_meter_rejects_overflow_and_bool(self):
        for bad in (dict(calls=1,input=513,output=1),dict(calls=True,input=1,output=1)):
            with self.assertRaises(ValueError):
                triage.meters(bad,1,512,64)

    def test_partial_log_is_not_a_cohort(self):
        with self.assertRaises(ValueError):
            triage.audit_part("",set(),0)


if __name__ == "__main__":
    unittest.main()
