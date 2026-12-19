import copy
import unittest

from experiments.public_longmemeval.v8_cross_run_diagnostic import DEPTHS, summarize


def fixture():
    ids = [f"case-{i}" for i in range(50)]
    dataset = "same"
    native = {"schema": "v8-native-candidate-loss/1", "dataset_sha256": dataset,
              "rows": [{"case_id": i, "ranking": [["a", 10]]} for i in ids]}
    trace = {"dataset": dataset, "rows": [{"case_id": i, "ranking": ["b"]} for i in ids]}
    coverage = {"split": "development", "cases": [
        {"case_id": i, "labelled_turns": int(j < 44), "category": "temporal",
         "handoff_512": {"all_full": int(j < 44)}} for j, i in enumerate(ids)]}
    score = {"schema": native["schema"], "cases": [
        {"case_id": i, "arms": {arm: {"required": 1, "guarded": int(k > 1),
                                     "complete": int(k > 1)} for k, arm in enumerate(DEPTHS)}}
        for i in ids[:44]]}
    labelled = {"schema": "v8-labelled-turn-diagnostic/1", "dataset": dataset, "cases": [
        {"case_id": i, "labelled_turn_count": 1, "category": "temporal",
         "status": "hypothesis", "literal_comparable": True, "literal_hit": 0}
        for i in ids[:44]]}
    return [ids, native, score, trace, coverage, labelled]


class CrossRunDiagnosticTests(unittest.TestCase):
    def test_independent_runs_not_a_funnel(self):
        report = summarize(*fixture())
        self.assertEqual(report["top8_order_different"], 50)
        self.assertEqual(report["totals"]["candidate32_complete"], 44)
        self.assertEqual(report["first_complete_depth_oracle"], {"candidate16": 44})
        self.assertIsNone(report["answer_accuracy"])
        self.assertFalse(report["causal_temporal_test"])

    def test_reject_duplicate_case(self):
        args = fixture()
        args[1]["rows"].append(copy.deepcopy(args[1]["rows"][0]))
        with self.assertRaises(ValueError):
            summarize(*args)

    def test_reject_different_dataset(self):
        args = fixture()
        args[3]["dataset"] = "other"
        with self.assertRaises(ValueError):
            summarize(*args)

    def test_reject_holdout(self):
        args = fixture()
        args[4]["split"] = "holdout"
        with self.assertRaises(ValueError):
            summarize(*args)

    def test_reject_false_count(self):
        args = fixture()
        args[2]["cases"][0]["arms"]["candidate32"]["guarded"] = True
        with self.assertRaises(ValueError):
            summarize(*args)

    def test_reject_label_mismatch(self):
        args = fixture()
        args[5]["cases"][0]["labelled_turn_count"] = 2
        with self.assertRaises(ValueError):
            summarize(*args)
