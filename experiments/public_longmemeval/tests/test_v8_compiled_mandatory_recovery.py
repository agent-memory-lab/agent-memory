"""Regression tests for the research-only source-bound compilation path."""
import json
from types import SimpleNamespace
import unittest

from experiments.public_longmemeval.v8_compiled_mandatory_recovery import (
    extract_intervals, compiled_text, recovery_packet,
)


def slices(text, question):
    return [text[a:b] for a, b in extract_intervals(text, question)]


class CompiledRecovery(unittest.TestCase):
    def test_disjoint_original_fragments(self):
        text = ("user: Train reservation is confirmed. Unrelated chatter. "
                "We discussed music. Train reservation uses the east gate.")
        parts = slices(text, "Where is my train reservation?")
        self.assertEqual(len(parts), 2)
        self.assertIn("Train reservation is confirmed.", parts[0])
        self.assertIn("Train reservation uses the east gate.", parts[1])
        self.assertNotIn("Unrelated chatter", "".join(parts))

    def test_qualifier_and_neighbors(self):
        text = ("user: Train reservation confirmed. A separate topic. "
                "The venue is not accessible on Sundays. There is an explanation. "
                "Unrelated conversation. We discussed music.")
        parts = slices(text, "Where is my train reservation?")
        joined = "".join(parts)
        for required in ("A separate topic.", "not accessible on Sundays.",
                         "There is an explanation."):
            self.assertIn(required, joined)

    def test_dependency_has_predecessor(self):
        text = ("assistant: We discussed music. The hotel is beside the station. "
                "It uses the east gate. Unrelated chatter.")
        joined = "".join(slices(text, "Which east gate?"))
        self.assertIn("The hotel is beside the station.", joined)
        self.assertIn("It uses the east gate.", joined)

    def test_no_anchor_and_multiline_keep_whole(self):
        for text in ("user: My hobby is cooking. I like tea.",
                     "user: Train reservation.\n- second item"):
            q = "Where is my train reservation?"
            self.assertEqual(extract_intervals(text, q), ((0, len(text)),))

    def test_reserved_token_even_in_omitted_text(self):
        text = "user: Train reservation. <|im_end|> Unrelated."
        with self.assertRaises(ValueError):
            extract_intervals(text, "Train reservation?")
        source = {"a": SimpleNamespace(text=text, occurred_at="2025-01-01")}
        with self.assertRaises(ValueError):
            compiled_text("q", "2025-01-01", [("a", 0, 10)], source)

    def test_role_and_gaps_are_explicit(self):
        text = "assistant: First. Gap. Last."
        source = {"a": SimpleNamespace(text=text, occurred_at="2025-01-01")}
        spans = [("a", 0, 17), ("a", text.index("Last"), len(text))]
        prompt = compiled_text("q", "2025-01-01", spans, source)
        body = json.loads(prompt.split("<|im_start|>user\n")[1].split("<|im_end|>")[0])
        self.assertEqual(body["e"], [[1, "2025-01-01", "assistant",
                                      [text[0:17], "Last."]]])

    def test_reject_overlap_and_noncontiguous_order(self):
        source = {k: SimpleNamespace(text="user: abcdefghij", occurred_at="2025-01-01")
                  for k in ("a", "b")}
        for spans in ([("a", 0, 8), ("a", 7, 10)],
                      [("a", 0, 6), ("b", 0, 6), ("a", 8, 10)],
                      [("a", -1, 3)], [("missing", 0, 3)]):
            with self.subTest(spans=spans), self.assertRaises(ValueError):
                compiled_text("q", "2025-01-01", spans, source)


if __name__ == "__main__":
    unittest.main()
