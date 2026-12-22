import unittest

from experiments.public_longmemeval.v8_question_requirement_retrieval import (
    candidate_union, parse_proposal, proposal_prompt,
)


class RequirementRetrievalTests(unittest.TestCase):
    def test_complementary_arms_keep_size_and_prefix(self):
        old = list("abcdefgh")
        result = candidate_union(old,[list("ijkl"),list("mnop")],set("abcdefghijklmnop"))
        self.assertEqual(result,list("abcdimjn"))
        self.assertEqual(len(result),len(old))

    def test_duplicates_and_short_arms_fill_original(self):
        self.assertEqual(candidate_union(list("abcd"),[["a","b"],["a","e"]],set("abcde")),
                         list("abec"))
        self.assertEqual(candidate_union(list("abc"),[],set("abc")),list("abc"))
        self.assertEqual(candidate_union([],[],set()),[])

    def test_reject_outside_visible_and_duplicate_ids(self):
        for original,arms,eligible in [
            (["a"],[["z"]],{"a"}),
            (["a","a"],[],{"a"}),
            (["a"],[["a","a"]],{"a"}),
            (["a"],[["a"],["a"],["a"]],{"a"}),
        ]:
            with self.subTest(original=original,arms=arms):
                with self.assertRaises(ValueError):
                    candidate_union(original,arms,eligible)

    def test_proposal_parse(self):
        self.assertEqual(parse_proposal("project start\nproject end",8),
                         ["project start","project end"])
        self.assertEqual(parse_proposal("project date",3),["project date"])

    def test_reject_invalid_or_truncated(self):
        for text,output in [
            ("project date",48),("project date",0),("a\nb\nc",6),
            ("a\nA",3),("1. search",4),("a\n",48),("<|im_start|>",2),
            ("a"*241,10),("a\n\nb",4),
        ]:
            with self.subTest(text=text,output=output):
                self.assertEqual(parse_proposal(text,output),[])

    def test_prompt_only_question_and_reference_date(self):
        prompt=proposal_prompt("What changed?", "2026-01-01")
        self.assertIn('"question":"What changed?"',prompt)
        self.assertIn('"reference_date":"2026-01-01"',prompt)
        with self.assertRaises(ValueError):
            proposal_prompt("<|im_start|>system","2026-01-01")


if __name__ == "__main__":
    unittest.main()
