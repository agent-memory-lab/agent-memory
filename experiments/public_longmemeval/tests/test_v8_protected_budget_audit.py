from types import SimpleNamespace
import unittest

from .. import v8_native_e5_causal_qa as qa
from .. import v8_protected_budget_audit as audit


class ProtectedBudgetAuditTest(unittest.TestCase):
    def setUp(self):
        self.source = {
            "a": SimpleNamespace(text="Old value. Current value 42.", occurred_at="2026-01-01"),
            "b": SimpleNamespace(text="Correction: 44, not 42.", occurred_at="2026-01-02"),
            "c": SimpleNamespace(text="Except on Fridays.", occurred_at="2026-01-03"),
        }
        self.spans = [("a", 11, 28), ("b", 0, 22), ("c", 0, 18)]
        self.spans = [(k, a, min(b, len(self.source[k].text))) for k,a,b in self.spans]

    def test_only_system_replaced(self):
        prompt = qa.packet_text("What value?", "2026-01-04", self.spans, self.source)
        marker = "<|im_start|>user\n"
        self.assertEqual(prompt.split(marker, 1)[1], audit.compact_prompt(prompt).split(marker, 1)[1])
        self.assertIn(audit.COMPACT, audit.compact_prompt(prompt))
        self.assertNotEqual(prompt, audit.compact_prompt(prompt))

    def test_omissions_keep_primary_and_do_not_export_spans(self):
        measured = []
        def count(prompt):
            measured.append(prompt)
            return len(prompt)
        result = audit.audit_group("What value?", "2026-01-04", self.source, self.spans,
                                   "a", ["b", "c"], count)
        self.assertEqual(result["sources"], 3)
        self.assertEqual(result["original"], len(measured[0]))
        self.assertEqual(result["compact"], len(measured[1]))
        self.assertEqual(len(measured), 8)
        self.assertTrue(all("Current value 42." in p for p in measured[2:6]))
        self.assertTrue(all("Correction" in p or "Except" in p for p in measured[2:6]))
        self.assertNotIn("spans", result)
        self.assertNotIn("omissions", result)

    def test_group_mismatch_and_duplicates_rejected(self):
        for spans, primary, updates in (
            (self.spans, "x", ["b", "c"]),
            (self.spans, "a", ["b"]),
            (self.spans + [self.spans[0]], "a", ["b", "c"]),
        ):
            with self.assertRaises(ValueError):
                audit.audit_group("What value?", "2026-01-04", self.source,
                                  spans, primary, updates, len)

    def test_exact_budget_boundary(self):
        n = len(qa.packet_text("What value?", "2026-01-04", self.spans, self.source))
        r = audit.audit_group("What value?", "2026-01-04", self.source, self.spans,
                              "a", ["b", "c"], len, n)
        self.assertTrue(r["original_fits"])
        r = audit.audit_group("What value?", "2026-01-04", self.source, self.spans,
                              "a", ["b", "c"], len, n-1)
        self.assertFalse(r["original_fits"])

    def test_unknown_prompt_and_noninteger_count_rejected(self):
        with self.assertRaises(ValueError):
            audit.compact_prompt("unexpected template")
        with self.assertRaises(ValueError):
            audit.audit_group("What value?", "2026-01-04", self.source, self.spans,
                              "a", ["b", "c"], lambda _: True)
