import unittest
from types import SimpleNamespace
from unittest.mock import patch

from experiments.public_longmemeval import v8_temporal_inventory_score as score


def row(text):
    return SimpleNamespace(text=text, occurred_at="2024-02-29T12:00:00+00:00")


class LabelledInventoryTests(unittest.TestCase):
    def test_decoy_dates_do_not_count_as_labelled_sources(self):
        pool = {"a": row("yesterday"), "b": row("2024-02-29"), "c": row("no date")}
        value = score.audit_case(pool, ("b", "c"), {"a", "c", "missing"})
        self.assertEqual(value["required"], 3)
        self.assertEqual(value["visible"]["records"], 2)
        self.assertEqual(value["top64"]["records"], 1)
        self.assertEqual(value["visible"]["sources"]["relative"], 1)
        self.assertEqual(value["top64"]["sources"]["iso_day"], 0)
        self.assertEqual(value["top64"]["with_surface"], 0)
        result = score.aggregate([value])
        self.assertEqual(result["top64_complete"], 0)
        self.assertEqual(result["required"], 3)

    def test_invalid_candidate_or_empty_annotations_rejected(self):
        pool = {"a": row("today")}
        for rank, required in [(("a", "a"), {"a"}), (("missing",), {"a"}), (("a",), set())]:
            with self.assertRaises(ValueError):
                score.audit_case(pool, rank, required)

    def test_frozen_inventory_drift_blocks_before_labels(self):
        with patch.object(score.shards, "official_cohort", return_value={"a"}), \
                patch.object(score.qa, "dev_inputs", return_value=({}, {})), \
                patch.object(score.inv, "collect", return_value=[]), \
                patch.object(score.qa, "projection") as project:
            with self.assertRaisesRegex(ValueError, "replay mismatch"):
                score.prepare(None)
            project.assert_not_called()


if __name__ == "__main__":
    unittest.main()
