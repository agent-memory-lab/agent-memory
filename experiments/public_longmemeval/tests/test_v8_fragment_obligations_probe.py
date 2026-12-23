"""Synthetic span-obligation guard; not a production or semantic sufficiency gate."""
from dataclasses import dataclass
from unittest import TestCase


@dataclass(frozen=True)
class Span:
    source: str
    revision: str  # Native authoritative revision, not a hash of the text alone.
    start: int
    end: int


def missing_obligations(selected, required, authorized):
    """Check reviewed all-of original spans against a fresh host-authorized snapshot.

    authorized maps source -> (native revision, source text). The caller must
    refresh it at delivery, and must validate the exact rendered packet separately.
    Obligations are reviewed evidence constraints, never evaluation labels.
    This checks interval containment, not semantic entailment or discovery.
    """
    selected, required = tuple(selected), tuple(required)
    if not required:
        raise ValueError("unreviewed obligations")
    for span in (*selected, *required):
        live = authorized.get(span.source)
        if (live is None or live[0] != span.revision
                or type(span.start) is not int or type(span.end) is not int
                or not 0 <= span.start < span.end <= len(live[1])):
            raise ValueError("invalid or stale span")
    return tuple(span for span in required if not any(
        item.source == span.source and item.revision == span.revision
        and item.start <= span.start and item.end >= span.end
        for item in selected))


class Obligations(TestCase):
    def setUp(self):
        self.text = "Atlas launch date is June 2. " + "Background. " * 100 + "Correction: July 4."
        self.live = {"x": ("r1", self.text)}
        self.old = Span("x", "r1", 0, len("Atlas launch date is June 2."))
        self.correction = Span("x", "r1", self.text.index("Correction:"), len(self.text))
        self.required = (self.old, self.correction)

    def test_source_presence_does_not_prove_update_presence(self):
        self.assertEqual({s.source for s in self.required} - {self.old.source}, set())
        self.assertEqual(missing_obligations([self.old], self.required, self.live), (self.correction,))

    def test_disjoint_spans_can_cover_two_distinct_obligations(self):
        self.assertEqual(missing_obligations([self.correction, self.old], self.required, self.live), ())

    def test_do_not_bridge_a_gap_inside_one_obligation(self):
        whole = Span("x", "r1", self.old.start, self.correction.end)
        self.assertEqual(missing_obligations(self.required, [whole], self.live), (whole,))

    def test_cross_source_all_of(self):
        other = Span("y", "r2", 0, 3)
        live = {**self.live, "y": ("r2", "Yes")}
        self.assertEqual(missing_obligations(self.required, (*self.required, other), live), (other,))
        self.assertEqual(missing_obligations((*self.required, other), (*self.required, other), live), ())

    def test_same_text_under_new_native_revision_is_stale(self):
        with self.assertRaisesRegex(ValueError, "stale"):
            missing_obligations(self.required, self.required, {"x": ("r3", self.text)})

    def test_revoke_after_selection(self):
        self.assertEqual(missing_obligations(self.required, self.required, self.live), ())
        with self.assertRaisesRegex(ValueError, "stale"):
            missing_obligations(self.required, self.required, {})

    def test_invalid_span_and_unreviewed(self):
        for start, end in ((False, 1), (0, len(self.text) + 1), (2, 2)):
            with self.assertRaisesRegex(ValueError, "stale"):
                missing_obligations([Span("x", "r1", start, end)], self.required, self.live)
        with self.assertRaisesRegex(ValueError, "unreviewed"):
            missing_obligations(self.required, [], self.live)

    def test_partial_correction_does_not_cover_full_correction(self):
        partial = Span("x", "r1", self.correction.start, self.correction.end - 3)
        self.assertEqual(missing_obligations([self.old, partial], self.required, self.live), (self.correction,))
