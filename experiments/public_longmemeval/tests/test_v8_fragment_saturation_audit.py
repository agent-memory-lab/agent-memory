from types import SimpleNamespace
from unittest import TestCase
from experiments.public_longmemeval.v8_fragment_saturation_audit import extension
from experiments.public_longmemeval.v8_shadow_fragment_fallback import select_spans


class SaturationAuditTests(TestCase):
    def source(self, text, date="2026-01-01"):
        return SimpleNamespace(text=text, occurred_at=date)

    def test_complementary_repeated_term(self):
        src={"a":self.source("user: Museum on Monday."),
             "b":self.source("user: Museum on Friday.", "2026-01-02")}
        render=lambda s:" ".join(src[k].text[a:b] for k,a,b in s)
        base,_,_=select_spans("museum", ["a","b"], src,render,len)
        self.assertEqual(len(base),1)
        ext,opts,scans=extension("museum",["a","b"],src,base,render,len)
        self.assertEqual({s[0] for s in ext},{"a","b"})
        self.assertEqual(len(opts),1)
        self.assertIn(base[0],ext)
        self.assertLessEqual(scans,32)

    def test_no_room_retains_original(self):
        src={"a":self.source("museum "+"x"*210),
             "b":self.source("museum "+"y"*100)}
        base=[["a",0,len(src["a"].text)]]
        render=lambda s:" ".join(src[k].text[a:b] for k,a,b in s)
        ext,opts,_=extension("museum",["a","b"],src,base,render,len)
        self.assertEqual((ext,opts),(base,[]))

    def test_does_not_change_other_constraints(self):
        src={str(i):self.source("museum") for i in range(5)}
        base=[[str(i),0,6] for i in range(4)]
        self.assertEqual(extension("museum",list(src),src,base,lambda _: "x",len),
                         (base,[],0))
        with self.assertRaises(ValueError):
            extension("museum",list(src),src,[["a",0,6]],lambda _: "x",len)

    def test_only_previously_covered_terms(self):
        src={"a":self.source("museum"),"b":self.source("garden")}
        base=[["a",0,6]]
        render=lambda s:" ".join(src[k].text[a:b] for k,a,b in s)
        self.assertEqual(extension("museum garden",list(src),src,base,render,len),
                         (base,[],0))

    def test_actual_render_count_not_fragment_length(self):
        src={"a":self.source("museum"),"b":self.source("museum")}
        base=[["a",0,6]]
        render=lambda s: "header " + ("x"*130)*len(s)
        ext,opts,_=extension("museum",list(src),src,base,render,len)
        self.assertEqual((ext,opts),(base,[]))
