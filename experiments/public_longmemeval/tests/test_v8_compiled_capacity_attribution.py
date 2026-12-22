"""Exact capacity attribution without a model or dataset."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from experiments.public_longmemeval import v8_compiled_capacity_attribution as cap


class CapacityTests(unittest.TestCase):
    def measure(self, source, mandatory, intervals, lengths, **limits):
        def render(q, d, spans, source):
            return tuple(spans)
        with (patch.object(cap.recovery, "extract_intervals", side_effect=lambda t, q: intervals[t]),
              patch.object(cap.recovery, "compiled_text", side_effect=render),
              patch.object(cap.qa, "render", return_value=())):
            return cap.measure_group("q", "date", source, mandatory,
                                     lambda rendered: lengths[rendered], **limits)

    def test_fragment_cap_only(self):
        source = {"a": SimpleNamespace(text="abcdefghij", occurred_at="1")}
        whole, compact = (("a", 0, 10),), (("a", 0, 1), ("a", 8, 10))
        result = self.measure(source, ("a",), {"abcdefghij": ((0, 1), (8, 10))},
                              {whole: 270, compact: 200, (): 80}, item_limit=1)
        self.assertEqual((result["feasible"], result["capped_feasible"]), (1, 0))
        self.assertEqual((result["min_tokens"], result["capped_min_tokens"]), (200, 270))

    def test_whole_can_be_cheaper_than_fragment(self):
        source = {"a": SimpleNamespace(text="abcdefghij", occurred_at="1")}
        whole, compact = (("a", 0, 10),), (("a", 0, 1), ("a", 8, 10))
        result = self.measure(source, ("a",), {"abcdefghij": ((0, 1), (8, 10))},
                              {whole: 256, compact: 270, (): 80})
        self.assertEqual((result["min_tokens"], result["capped_feasible"]), (256, 1))

    def test_no_fragment_alternative(self):
        source = {"a": SimpleNamespace(text="abc", occurred_at="1")}
        result = self.measure(source, ("a",), {"abc": ((0, 3),)},
                              {(("a", 0, 3),): 257, (): 80})
        self.assertEqual((result["combinations"], result["compressible"], result["feasible"]), (1, 0, 0))

    def test_source_order_and_nonadditive_count(self):
        source = {"z": SimpleNamespace(text="abc", occurred_at="1"),
                  "a": SimpleNamespace(text="def", occurred_at="2")}
        result = self.measure(source, ("a", "z"), {"abc": ((0, 3),), "def": ((0, 3),)},
                              {(("z", 0, 3), ("a", 0, 3)): 255, (): 80})
        self.assertEqual((result["sources"], result["capped_min_tokens"]), (2, 255))

    def test_duplicate_sources_rejected(self):
        with self.assertRaises(ValueError):
            cap.measure_group("q", "date", {}, ("a", "a"), len)


if __name__ == "__main__":
    unittest.main()
