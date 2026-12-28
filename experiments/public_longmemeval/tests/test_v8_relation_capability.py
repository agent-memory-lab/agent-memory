import json
import unittest
from collections import Counter

from experiments.public_longmemeval import v8_relation_capability as cap


class RelationCapabilityTest(unittest.TestCase):
    def test_same_visible_inputs_and_no_gold(self):
        for case in cap.CASES:
            req = cap.request(case)
            a, b = [cap.render(req, arm).split("<|im_start|>user\n",1)[1]
                    for arm in cap.ARMS]
            self.assertEqual(a,b)
            body = json.loads(a.split("<|im_end|>",1)[0])
            self.assertEqual(set(body), {"question","date","premises","evidence"})
            self.assertEqual(len(body["evidence"]),2)
            self.assertEqual(len(body["premises"]),1)

    def test_strict_scope_and_binding(self):
        req = cap.request(cap.CASES[0])
        self.assertEqual(cap.decode(req,"legacy","1:S\n2:I"),"SI")
        self.assertEqual(cap.decode(req,"compact","SI"),"SI")
        for raw in ("S","S I","SI because","SX","S\nI","<think>SI"):
            with self.assertRaises(ValueError):
                cap.decode(req,"compact",raw)
        with self.assertRaises(ValueError):
            cap.decode(req,"legacy","1:S\n1:I")

    def test_paired_ledger_and_separate_failure(self):
        meter, finishes, rows = Counter(), [], []
        def predict(prompt):
            n = 120
            meter.update(calls=1,input=n,output=2)
            finishes.append(dict(call_index=meter["calls"],input=n,output=2,finish_reason="stop"))
            return "SI", n, 2
        cap.run(lambda _:120,predict,meter,lambda tag,row:rows.append((tag,row)),finishes)
        result = rows[-1][1]
        self.assertEqual(result["usage"]["calls"],16)
        self.assertEqual(result["arms"]["legacy"]["valid"],0)
        self.assertEqual(result["arms"]["compact"]["valid"],8)
        self.assertLess(result["arms"]["compact"]["exact"],8)
        self.assertFalse(result["formal_gate"])
        self.assertFalse(result["capability_pass"])

    def test_preflight_before_generation(self):
        def forbidden(_):
            self.fail("generation on invalid budget")
        with self.assertRaises(ValueError):
            cap.run(lambda _:1025,forbidden,Counter(),lambda *_:None,[])
