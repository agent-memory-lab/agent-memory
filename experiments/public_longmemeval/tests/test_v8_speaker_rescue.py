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
