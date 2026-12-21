from datetime import datetime
from types import SimpleNamespace
import unittest

from experiments.public_longmemeval import v8_speaker_rescue as s


class Recovery(unittest.TestCase):
    def test_existing_or_unsupported_plans_cannot_trigger(self):
        p = SimpleNamespace(status="over_budget", citations=(), prompt=None)
        d = dict(branch="mandatory_update", update_ids=["src"])
        q = "When did I buy the bike?"
        self.assertTrue(s.eligible(q, d, p))
        for text in ["Which bike?", "When did you recommend I buy it?", "What should I do?"]:
            self.assertFalse(s.eligible(text, d, p))
        for change in [dict(branch="dependent_all"), dict(update_ids=[])]:
            self.assertFalse(s.eligible(q, {**d, **change}, p))
        for change in [dict(status="partial"), dict(prompt="some"), dict(citations=("x",))]:
            self.assertFalse(s.eligible(q, d, SimpleNamespace(**{**vars(p), **change})))

    def test_roles_from_host_only(self):
        t = "2026-09-01T00:00:00+00:00"
        q = dict(case_id="q", question_date=t)
        body = "user: I am the user."
        item = SimpleNamespace(id="s.t0000", metadata={}, occurred_at=datetime.fromisoformat(t),
                               text="assistant: "+body)
        c = dict(case_id="q", sessions=[dict(source_id="s", occurred_at=t,
                                              turns=[dict(role="assistant", content=body)])])
        self.assertEqual(s.host_roles(q, c, [item])[item.id], ("assistant", body))
        for change in [dict(question_date="2026-08-31T23:59:59+00:00"), dict(case_id="z"),
                       dict(question_date=t[:-6])]:
            self.assertRaises(ValueError, s.host_roles, {**q, **change}, c, [item])
        self.assertRaises(ValueError, s.host_roles, q, c, [item, item])
        for change in [dict(metadata={"excerpt": True}), dict(text=body)]:
            self.assertRaises(ValueError, s.host_roles, q, c, [SimpleNamespace(**{**vars(item), **change})])

    def test_never_exclude_user_amendment(self):
        roles = {"a": ("assistant", "Try not to use the old account."),
                 "u": ("user", "Try not to use the old account."),
                 "c": ("assistant", "Try calling first. The permit is not valid.")}
        self.assertEqual(s.exclusions("strict", roles, roles), set())
        self.assertEqual(s.exclusions("speaker", roles, roles), {"a"})
        self.assertEqual(s.exclusions("author_probe", roles, roles), {"a", "c"})
        self.assertRaises(ValueError, s.exclusions, "unknown", roles, roles)
        for text in ("You could try that instead.", "Try X unless Y.", "Try again because it changed.",
                     "You said not to call.", "You should avoid it. Your permit is invalid."):
            self.assertFalse(s.advice_only("assistant", text))

    def test_search_is_bounded_and_protected(self):
        keys = list("abcdefgh")
        hits = {k: {"t"} for k in keys}
        trials = list(s.support_sets(keys, ["b", "c", "extra"], hits))
        self.assertEqual(len(trials), 92)
        for chosen, required in trials:
            self.assertFalse(set(chosen) & set(required))
            self.assertTrue({"b", "c", "extra"} <= set(chosen+required))
        with self.assertRaises(ValueError):
            list(s.support_sets(keys+["a"], [], hits))
        with self.assertRaises(ValueError):
            list(s.support_sets(["a", "a"], [], {"a": {"test"}}))


class Counterevidence(unittest.TestCase):
    def screen(self, mode, text, prefix="", suffix=""):
        start = len("assistant: "+prefix)
        u = SimpleNamespace(span=SimpleNamespace(start=start, end=start+len(text)))
        roles = {"a": ("assistant", prefix+text+suffix), "p": ("user", "I filed it.")}
        return s.scope_decision(mode, roles, {"a": u})

    def test_instruction_and_ordinary_counterexample(self):
        for mode in s.DIAGNOSTICS:
            self.assertEqual(self.screen(mode, "Do not forget the address."), "propose")
            for text in ["Your application was not accepted.", "Correction: you never filed it.",
                         "That was not the date.", "Do not call because the pass is invalid.",
                         "The plan changed today.", "I found that your ticket cannot be used.",
                         "You told me you didn't file it.", "I submitted a request instead.",
                         "Try calling first. The permit is not valid.", "Your license expired.",
                         "The document is valid unless canceled.", "更正，申请已撤销。"]:
                self.assertNotEqual(self.screen(mode, text), "propose", text)

    def test_disconnected_change_is_still_blocked(self):
        for mode in s.DIAGNOSTICS:
            for outside in (" Your appointment moved.", " It was not signed.", " You said it expired."):
                self.assertNotEqual(self.screen(mode, "Do not forget the address.", suffix=outside), "propose")
                self.assertNotEqual(self.screen(mode, "Do not forget the address.", prefix=outside), "propose")

    def test_unattached_user_change_and_malformed_interval(self):
        self.assertEqual(s.scope_decision("context", {"k": ("user", "Correction: tomorrow.")}, {}),
                         "unbound_user_revision")
        with self.assertRaises(ValueError):
            s.scope_decision("context", {"k": ("assistant", "Prepare.")},
                             {"k": SimpleNamespace(span=SimpleNamespace(start=2, end=120))})

    def test_conditional_suggestion_separated_from_fact(self):
        self.assertEqual(self.screen("context", "If not needed, skip this step."), "propose")
        self.assertNotEqual(self.screen("advice", "If not needed, skip this step."), "propose")
        self.assertNotEqual(self.screen("context", "If your access was not approved, call."), "propose")


class FullReminder(unittest.TestCase):
    def gate(self, body, text=None, question="Where is my appointment?"):
        if text is None:
            text = body
        t = SimpleNamespace(span=SimpleNamespace(start=0, end=len("assistant: "+text)))
        roles = {"a": ("assistant", body), "u": ("user", "My appointment is at noon in Hall A.")}
        return s.reminder_gate(question, roles, {"a": t})

    def test_matched_reminder_only(self):
        self.assertEqual(self.gate("Do not forget the appointment."), "propose")
        self.assertEqual(self.gate("Please don't forget your appointment!"), "propose")
        self.assertNotEqual(self.gate("Do not forget the appointment.", question="Where is my reappointment?"), "propose")
        self.assertNotEqual(self.gate("Do not forget the appointment tomorrow.",
                                      question="Where is my appointment tomorrow?"), "propose")

    def test_no_lost_counterevidence(self):
        reminder = "Do not forget the appointment."
        for suffix in (" The venue is now Hall B.", " The clerk says Thursday.",
                       " The appointment is at five, not three.", "\nLocation: East.",
                       " The original time stands.", " It starts at 11:15."):
            self.assertNotEqual(self.gate(reminder+suffix, reminder), "propose")
        for text in ("Do not use the appointment time from the first email.",
                     "Do not rely on the earlier appointment date.",
                     "Don't use the old appointment address.", "Do not forget the new appointment.",
                     "Do not forget the appointment is tomorrow.", "Try not to use the old form."):
            self.assertNotEqual(self.gate(text), "propose")

    def test_vetoes_cannot_be_overridden(self):
        for text in ("Your time was not approved.", "Correction: please don't forget the appointment.",
                     "Do not forget your appointment unless rescheduled."):
            self.assertNotEqual(self.gate(text), "propose")
