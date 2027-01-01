"""Independent coverage scoring contracts; no model, raw benchmark or gold."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from experiments.public_longmemeval import v8_relation_coverage as c


class TestRelationCoverage(unittest.TestCase):
    def row(self):
        return dict(ranked=["a","b","c"], core=["a"], arms={
            "full": dict(packet=["a","b"], status="ready"),
            "lexical": dict(packet=["a","b"], status="ready"),
            "relation": dict(packet=["a","c"], status="ready")})

    def test_gain_and_loss(self):
        row = self.row()
        gained = c.score_case(row, {"a","c"}, {"a","b","c"})
        self.assertEqual((gained["added"], gained["displaced"]), (1,0))
        self.assertEqual(gained["arms"]["relation"]["complete"], 1)
        lost = c.score_case(row, {"a","b"}, {"a","b","c"})
        self.assertEqual((lost["added"], lost["displaced"]), (0,1))
        self.assertEqual(lost["arms"]["relation"]["complete"], 0)

    def test_invisible_label_not_counted_as_recall(self):
        result = c.score_case(self.row(), {"a","unseen"}, {"a","b","c"})
        self.assertEqual((result["required"], result["visible"]), (2,1))
        self.assertEqual(result["arms"]["full"]["complete"], 0)

    def test_out_of_pool_or_core_replacement(self):
        for packet in (["a","d"], ["b","c"], ["a","a"]):
            row = self.row()
            row["arms"]["relation"]["packet"] = packet
            with self.subTest(packet=packet), self.assertRaises(ValueError):
                c.score_case(row, {"a"}, {"a","b","c","d"})

    def test_seal_mismatch_fails_before_parse(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_bytes(b"not-json")
            with self.assertRaisesRegex(ValueError, "seal mismatch"):
                c.read_frozen(path, 1024)
