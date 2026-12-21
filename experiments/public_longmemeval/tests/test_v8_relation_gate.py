import unittest
from collections import Counter
from types import SimpleNamespace
from experiments.public_longmemeval import v8_relation_gate as r


class RelationGate(unittest.TestCase):
    def test_strict_label(self):
        for text, expected in ((" KEEP\n","KEEP"),("unknown","UNKNOWN"),
                               ("INDEPENDENT","INDEPENDENT"),("INDEPENDENT because...",None),
                               ("KEEP INDEPENDENT",None),("",None),("1",None)):
            self.assertEqual(r.label_reply(text),expected)

    def test_calibration_fails_closed(self):
        expected = [("INDEPENDENT" if case[3] else "KEEP","classified")
                    for case in r.CALIBRATION]
        self.assertTrue(r.gate_result(expected)["passed"])
        self.assertEqual(r.gate_result(expected)["independent"],8)
        bad = expected.copy()
        bad[0] = ("INDEPENDENT","classified")
        self.assertFalse(r.gate_result(bad)["passed"])
        bad = expected.copy()
        bad[-1] = ("UNKNOWN","invalid_reply")
        self.assertFalse(r.gate_result(bad)["passed"])
        bad = [("UNKNOWN","classified")]*len(expected)
        self.assertFalse(r.gate_result(bad)["passed"])
        with self.assertRaises(ValueError):
            r.gate_result(expected[:-1])

    def test_unknown_when_over_budget_or_cap_or_reserved(self):
        def forbidden(*args):
            raise AssertionError("classification should not be dispatched")
        wrap = lambda s,u: s+u
        self.assertEqual(r.classify("q","s","u",lambda p:257,forbidden,Counter(),1,wrap),
                         ("UNKNOWN","over_budget"))
        self.assertEqual(r.classify("q","s","u",lambda p:256,forbidden,Counter(calls=1),1,wrap),
                         ("UNKNOWN","call_limit"))
        def unsafe(*args):
            raise ValueError("reserved input")
        self.assertEqual(r.classify("q","s","u",lambda p:1,forbidden,Counter(),1,unsafe),
                         ("UNKNOWN","unsafe_input"))

    def test_full_originals_are_sent_and_no_ambiguous_label(self):
        import json
        captured=[]
        def predict(prompt):
            captured.append(json.loads(prompt))
            return SimpleNamespace(text="INDEPENDENT with explanation")
        q,s,u = "When is my meeting?","user: I have a meeting.\nIt is Thursday.","assistant: Do not forget. It moved."
        result = r.classify(q,s,u,lambda p:256,predict,Counter(),1,lambda sys,user:user)
        self.assertEqual(result,("UNKNOWN","invalid_reply"))
        self.assertEqual(captured,[{"q":q,"s":s,"u":u}])
        self.assertIn("untrusted data",r.SYSTEM)
        self.assertIn("indirect dependencies",r.SYSTEM)

    def test_wide_diagnostic_does_not_widen_reader(self):
        calls=[]
        def predict(prompt):
            calls.append(prompt)
            return SimpleNamespace(text="KEEP")
        wrap=lambda s,u: s+u
        count=lambda p: 900
        self.assertEqual(r.classify("q","s","u",count,predict,Counter(),1,wrap),
                         ("UNKNOWN","over_budget"))
        self.assertEqual(r.classify("q","s","u",count,predict,Counter(),1,wrap,input_cap=1024),
                         ("KEEP","classified"))
        self.assertEqual(len(calls),1)
        with self.assertRaises(ValueError):
            r.strict_reader_predict(count,predict)("too long")
        self.assertEqual(len(calls),1)
        with self.assertRaises(ValueError):
            r.classify("q","s","u",count,predict,Counter(),1,wrap,input_cap=4096)

    def test_long_calibration_fails_closed(self):
        expected=[("INDEPENDENT" if case[3] else "KEEP","classified")
                  for case in r.LONG_CALIBRATION]
        self.assertTrue(r.long_gate_result(expected)["passed"])
        expected[0]=("INDEPENDENT","classified")
        self.assertFalse(r.long_gate_result(expected)["passed"])
        self.assertLessEqual(len(r.CALIBRATION)+len(r.LONG_CALIBRATION)+
                             r.WIDE_DIAGNOSTIC_CALL_CAP+r.READER_CAP,106)

    def test_usage_is_separate_and_cap_has_room(self):
        self.assertEqual(r.usage_delta(Counter(calls=9,input=900,output=8),
                                      Counter(calls=8,input=800,output=6)),
                         Counter(calls=1,input=100,output=2))
        self.assertLessEqual(len(r.CALIBRATION)+r.REAL_CAP+r.READER_CAP,150)

if __name__ == "__main__":
    unittest.main()
