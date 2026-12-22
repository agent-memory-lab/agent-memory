from datetime import datetime
from unittest import TestCase

from experiments.public_longmemeval.v8_shadow_day_binding import clauses, endpoints, propose, exact_days


class ShadowDayBindingTests(TestCase):
    def setUp(self):
        self.anchor = datetime.fromisoformat("2026-03-10T00:30:00+08:00")
        self.question = "How many days after I visited the city museum did I finish the garden project?"
        self.a = self.row("I visited the city museum two days ago.", "a")
        self.b = self.row("I finished the garden project yesterday.", "b")
        # No stemming: match question wording explicitly in the synthetic control.
        self.question = "How many days after I visited the city museum did I finished the garden project?"

    def row(self,text,source,role="user"):
        return clauses({"role":role,"content":text}, source, self.anchor)

    def test_explicit_pair_and_source_binding(self):
        result = propose(self.question, self.a+self.b)
        self.assertEqual((result["status"],result["days"]),("hypothesis",1))
        self.assertEqual([x["source"] for x in result["bindings"]],["a","b"])
        self.assertTrue(all("assumed-utc" in x["anchor_provenance"] for x in result["bindings"]))

    def test_before_direction(self):
        result = propose("How many days before I finished the garden project did I visited the city museum?",self.a+self.b)
        self.assertEqual((result["status"],result["days"]),("hypothesis",1))

    def test_wrong_direction_rejected(self):
        result = propose("How many days after I finished the garden project did I visited the city museum?",self.a+self.b)
        self.assertEqual(result["status"],"direction_conflict")

    def test_competing_correction_rejected(self):
        c = self.row("Actually I visited the city museum yesterday.", "c")
        self.assertEqual(propose(self.question,self.a+self.b+c)["status"],"unbound")

    def test_future_plan_negation_reported_speech_rejected(self):
        for text in ("I will finished the garden project tomorrow.",
                     "I never finished the garden project yesterday.",
                     "I said I finished the garden project yesterday.",
                     "I planned to finished the garden project yesterday."):
            with self.subTest(text=text):
                self.assertEqual(propose(self.question,self.a+self.row(text,"b"))["status"],"unbound")

    def test_assistant_not_authority(self):
        self.assertEqual(propose(self.question,self.a+self.row("I finished the garden project yesterday.","b","assistant"))["status"],"unbound")

    def test_duplicate_candidate_and_ambiguous_date_rejected(self):
        self.assertEqual(propose(self.question,self.a+self.b+self.row("I finished the garden project yesterday.","c"))["status"],"unbound")
        self.assertEqual(propose(self.question,self.a+self.row("I finished the garden project yesterday or today.","b"))["status"],"unbound")

    def test_same_clause_not_two_events(self):
        r = self.row("I visited the city museum and I finished the garden project yesterday.","a")
        self.assertEqual(propose(self.question,r)["status"],"same_clause")

    def test_refuse_unsupported_question(self):
        for q in ("How many weeks after I visited the city museum did I finished the garden project?",
                  "How many days between museum and museum?",
                  "How many days between visiting the city museum and finishing the garden project and visiting friends?"):
            self.assertIsNone(endpoints(q))

    def test_exact_numeric_diagnostic_never_coerces(self):
        self.assertEqual(exact_days("12 days"),12)
        self.assertEqual(exact_days(0),0)
        for ref in ("about 12 days","12-13 days","two weeks","12.5 days",True,["12"]):
            self.assertIsNone(exact_days(ref))
