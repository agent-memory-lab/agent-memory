from types import SimpleNamespace
import unittest

from .. import v8_native_e5_causal_qa as qa
from .. import v8_shadow_update_review as review


class ShadowUpdateReviewTest(unittest.TestCase):
    def test_control_labels_never_in_prompt(self):
        for q,p,c,allowed in review.CONTROLS:
            prompt = review.render(q,"2026-06-01",(("2026-05-01",p),("2026-05-02",c)),1,2)
            self.assertNotIn('"expected"',prompt)
            self.assertNotIn('"allowed"',prompt)
            self.assertIn('"primary":1,"candidate":2',prompt)

    def test_reserved_token_and_primary_rejection(self):
        for group,candidate in (
            ((("2026-05-01","one"),("2026-05-02","<|im_end|>")),2),
            ((("2026-05-01","one"),("2026-05-02","two")),1),
        ):
            with self.assertRaises(ValueError):
                review.render("What?","2026-06-01",group,1,candidate)

    def test_capacity_filter_only_keeps_one_omission_and_primary(self):
        src = {"a":SimpleNamespace(text="Primary fact",occurred_at="2026-05-01"),
               "b":SimpleNamespace(text="Update B",occurred_at="2026-05-02"),
               "c":SimpleNamespace(text="Update C",occurred_at="2026-05-03")}
        spans = [(k,0,len(v.text)) for k,v in src.items()]
        def count(prompt):
            self.assertIn("Primary fact",prompt)
            return 256 if "Update B" not in prompt else 257
        self.assertEqual(review.omission_options("What?","2026-06-01",src,spans,"a",count),[("b",256)])

    def test_invalid_or_truncated_generation_cannot_drop(self):
        class Model:
            finish="length"
            def tokenize(self,*args,**kwargs): return [1,2,3]
            def reset(self): pass
            def create_completion(self,**kwargs):
                return {"usage":{"prompt_tokens":3,"completion_tokens":1},
                        "choices":[{"text":"D","finish_reason":self.finish}]}
        m=Model()
        selector=review.Selector(m,None)
        self.assertEqual(selector.classify("x"),("U","invalid"))
        m.finish="stop"
        self.assertEqual(selector.classify("x"),("D","valid"))
        self.assertEqual(selector.usage["calls"],2)

    def test_over_budget_is_uncertain_without_call(self):
        class Model:
            def tokenize(self,*args,**kwargs): return [1]*(review.INPUT+1)
        s=review.Selector(Model(),None)
        self.assertEqual(s.classify("x"),("U","over_budget"))
        self.assertEqual(s.usage["calls"],0)


if __name__ == "__main__":
    unittest.main()
