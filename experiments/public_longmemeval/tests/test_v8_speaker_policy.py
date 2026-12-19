import unittest

from experiments.public_longmemeval.v8_speaker_policy import reserve


class SpeakerPolicyTests(unittest.TestCase):
    def test_self_question_does_not_reserve_all_generic_advice(self):
        self.assertFalse(reserve("Where did I park?", "assistant", "Don't forget your ticket."))

    def test_direct_and_cross_speaker_amendments(self):
        for text in ("You didn\u0027t book it.", "You changed the booking.", "Correction: gate A.", "Not yet open.",
                     "The date is wrong.", "Except for weekends.", "不再有效。"):
            self.assertTrue(reserve("Did I park there?", "assistant", text))
        for role in ("user", "tool", None):
            self.assertTrue(reserve("Where did I park?", role, "It wasn't by the gate."))

    def test_ambiguous_perspective_keeps_dependency(self):
        for question in ("Where?", "What did you tell me?", "What was your advice?",
                         "What did the assistant advise me to buy?"):
            self.assertTrue(reserve(question, "assistant", "Don't go."))
