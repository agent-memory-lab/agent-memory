"""Exercise native field evidence with host-bound source coordinates."""
import unittest
from dataclasses import replace
from datetime import datetime, UTC

from agent_memory.domain import AtomDraft, MemoryEvent, MemoryScope
from agent_memory.fact_qualification import qualification_reasons
from experiments.public_longmemeval.v8_field_quote_binding import bind_primary_quotes


class FieldQuoteBindingTests(unittest.TestCase):
    def setUp(self):
        self.event = MemoryEvent(
            MemoryScope("test", user_id="alice", session_id="s"),
            "message", "Alice uses 蓝色 ink only at work, except on Fridays.",
            id="original", occurred_at=datetime(2026, 12, 1, tzinfo=UTC),
        )
        self.draft = AtomDraft(
            "alice", "ink_color", "蓝色", "Alice uses blue ink",
            self.event.content, conditions=("at work",), exceptions=("Fridays",),
        )
        self.quotes = {
            "subject_id": [["Alice"]],
            "predicate": [["uses", "ink"]],
            "value": [["蓝色"]],
            "conditions": [["only at work"]],
            "exceptions": [["except on Fridays"]],
        }

    def test_exact_native_spans_and_qualification(self):
        draft = bind_primary_quotes(self.event, self.draft, self.quotes)
        self.assertEqual(len(draft.field_evidence), 5)
        for proof in draft.field_evidence:
            self.assertTrue(proof.supported_by(self.event))
            for group in proof.alternatives:
                for span in group:
                    self.assertEqual(span.source_event_id, "original")
                    self.assertEqual(self.event.content[span.start:span.end], span.quote)
        self.assertEqual(qualification_reasons(self.event, draft, self.quotes),
                         ["qualified_fact_requires_contextual_projection"])
        self.assertEqual(self.draft.field_evidence, ())

    def test_never_drop_qualifier_or_fabricate_field(self):
        for key in self.quotes:
            with self.subTest(key=key), self.assertRaises(ValueError):
                bind_primary_quotes(self.event, self.draft,
                                    {k: v for k, v in self.quotes.items() if k != key})
        with self.assertRaises(ValueError):
            bind_primary_quotes(self.event, self.draft, {**self.quotes, "authority": [["Alice"]]})

    def test_ambiguity_missing_and_bad_branch_are_rejected(self):
        for value in ([["green"]], [["蓝色"], ["green"]], [[]], [[""]], [[True]], [["蓝色", "蓝色"]]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                bind_primary_quotes(self.event, self.draft, {**self.quotes, "value": value})
        repeated = replace(self.event, content=self.event.content + " 蓝色")
        with self.assertRaises(ValueError):
            bind_primary_quotes(repeated, self.draft, self.quotes)

    def test_identity_change_and_overwrite_fail(self):
        draft = bind_primary_quotes(self.event, self.draft, self.quotes)
        other = replace(self.event, id="different")
        self.assertTrue(all(not proof.supported_by(other) for proof in draft.field_evidence))
        with self.assertRaises(ValueError):
            bind_primary_quotes(self.event, draft, self.quotes)

    def test_time_and_negation_require_separate_binding(self):
        draft = replace(self.draft, negated=True, valid_from=self.event.occurred_at)
        with self.assertRaises(ValueError):
            bind_primary_quotes(self.event, draft, self.quotes)

    def test_alternative_branches_use_native_semantics(self):
        bound = bind_primary_quotes(self.event, self.draft, {
            **self.quotes, "predicate": [["uses", "ink"], ["uses 蓝色 ink"]]
        })
        proof = next(p for p in bound.field_evidence if p.field == "predicate")
        self.assertEqual([len(g) for g in proof.alternatives], [2, 1])
        self.assertTrue(proof.supported_by(self.event))


if __name__ == "__main__":
    unittest.main()
