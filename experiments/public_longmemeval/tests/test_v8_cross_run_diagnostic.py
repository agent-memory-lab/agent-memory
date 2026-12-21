import copy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from experiments.public_longmemeval import v8_cross_run_diagnostic as diagnostic
from experiments.public_longmemeval.v8_cross_run_diagnostic import (
    DATASET_SHA, DEPTHS, PROTOCOL, READER, SPANQA, run, summarize,
)


def control(case, answerable):
    spans = [["a", 0, 10]]
    receipt = dict(sent=spans, delivered=spans, declared=spans, status="proposed",
                   calls=1, input=42, output=0, literal="abc", reader_literal="abc")
    frozen = dict(ranking=["a", "b"], pool=["a", "b"], reader=receipt,
                  plan=dict(spans=spans, tokens=42, status="partial"))
    full = int(answerable)
    stage = dict(any_turns=full, full_turns=full, all_full=full)
    score = dict(pool_turns=full, pool_all=full, sent=stage.copy(), delivered=stage.copy(),
                 declared=stage.copy(), status="proposed", calls=1, input=42, output=0,
                 proposal=1, comparable=full, exact=0, exact_all_sources=0,
                 returns_on_abstention=int(not answerable))
    return (dict(case_id=case, ranking=["b", "a"], bm25_native256=frozen),
            dict(case_id=case, labelled_turns=full, category="temporal-reasoning",
                 handoff_512={"all_full": full}, bm25_native256=score))


def fixture():
    ids = [f"case-{i}" for i in range(50)]
    rows, results = zip(*(control(i, j < 44) for j, i in enumerate(ids)))
    native = {"schema": "v8-native-candidate-loss/1", "dataset_sha256": DATASET_SHA,
              "rows": [dict(case_id=i, ranking=[["a", 10], ["b", 20]],
                            arms={"candidate8": {"guarded": ["a", "b"]}}) for i in ids]}
    trace = dict(protocol=PROTOCOL, dataset=DATASET_SHA, reader=READER, spanqa=SPANQA,
                 rows=list(rows))
    coverage = dict(protocol=PROTOCOL, split="development", cases=list(results),
                    bm25_native256=dict(reader=SPANQA, input_cap=256,
                                        totals=dict(calls=50, input=2100, proposal=50,
                                                    returns_on_abstention=6, comparable=44, exact=0,
                                                    exact_all_sources=0)))
    score = {"schema": native["schema"], "cases": [
        {"case_id": i, "arms": {arm: {"required": 1, "guarded": int(k > 0),
                                     "complete": int(k > 0)} for k, arm in enumerate(DEPTHS)}}
        for i in ids[:44]]}
    labelled = {"schema": "v8-labelled-turn-diagnostic/1", "dataset": DATASET_SHA,
                "reader": READER, "input_cap": 256, "output_cap": 48, "cases": [
                    {"case_id": i, "labelled_turn_count": 1, "category": "temporal-reasoning",
                     "status": "hypothesis", "literal_comparable": True, "literal_hit": 0}
                    for i in ids[:44]]}
    return [ids, native, score, trace, coverage, labelled]


class CrossRunDiagnosticTests(unittest.TestCase):
    def test_paired_bm25_and_independent_role_ranking(self):
        args = fixture()
        args[1]["rows"].reverse()
        report = summarize(*args)
        self.assertEqual(report["top8_order_different"], 50)
        self.assertEqual(report["totals"]["candidate32_complete"], 44)
        self.assertEqual(report["first_complete_depth_oracle"], {"candidate8": 44})
        paired = report["bm25_native256"]
        self.assertEqual(paired["ordered_pools_matched"], 50)
        self.assertEqual(paired["first_gap"], {"declared_complete": 44})
        self.assertEqual(paired["usage_and_literal"]["returns_on_abstention"], 6)
        self.assertIsNone(report["answer_accuracy"])
        self.assertFalse(report["causal_temporal_test"])

    def test_first_gap_is_mutually_exclusive(self):
        args = fixture()
        controls = [row["bm25_native256"] for row in args[3]["rows"]]
        scores = [row["bm25_native256"] for row in args[4]["cases"]]
        args[2]["cases"][0]["arms"]["candidate8"].update(complete=0, guarded=0)
        scores[0].update(pool_all=0, pool_turns=0)
        for i in range(5):
            for stage in diagnostic.STAGES[i-2 if i >= 2 else 0:]:
                scores[i][stage].update(any_turns=0, full_turns=0, all_full=0)
        for i, status in ((1, "over_budget"), (3, "abstained")):
            controls[i]["reader"].update(delivered=[], declared=[], literal=None,
                                         reader_literal=None, status=status)
            scores[i].update(proposal=0, status=status)
        controls[1]["reader"].update(input=0, calls=0, sent=[])
        controls[1]["plan"].update(spans=[], tokens=0, status="over_budget")
        scores[1].update(input=0, calls=0)
        controls[4]["reader"].update(sent=[["a", 0, 10], ["b", 0, 20]],
                                     delivered=[["a", 0, 10], ["b", 0, 20]],
                                     declared=[["b", 0, 20]])
        controls[4]["plan"]["spans"] = controls[4]["reader"]["sent"]
        args[4]["bm25_native256"]["totals"].update(calls=49, input=2058, proposal=48)
        result = summarize(*args)["bm25_native256"]["first_gap"]
        self.assertEqual(result, {"candidate_incomplete": 1, "no_dispatch": 1,
                                  "sent_incomplete": 1, "delivered_incomplete": 1,
                                  "declared_incomplete": 1, "declared_complete": 39})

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

    def test_missing_protocol_or_model(self):
        for index, key in ((3, "protocol"), (4, "protocol"), (5, "reader"), (3, "spanqa")):
            with self.subTest(key=key, index=index), self.assertRaises(ValueError):
                args = fixture()
                del args[index][key]
                summarize(*args)

    def test_invalid_frozen_metadata(self):
        for index, key in ((3, "protocol"), (4, "protocol"), (5, "schema"),
                           (3, "reader"), (3, "spanqa"), (5, "input_cap")):
            with self.subTest(key=key, index=index), self.assertRaises(ValueError):
                args = fixture()
                args[index][key] = "different"
                summarize(*args)

    def test_wrong_pool_or_ranking_including_abstention(self):
        for key in ("ranking", "pool"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                args = fixture()
                args[3]["rows"][-1]["bm25_native256"][key].reverse()
                summarize(*args)

    def test_missing_bm25_arm_cannot_fallback_to_role_ranking(self):
        args = fixture()
        del args[3]["rows"][0]["bm25_native256"]
        with self.assertRaises(ValueError):
            summarize(*args)

    def test_mismatch_and_impossible_receipts(self):
        for key, value in (("calls", True), ("input", 256), ("pool_turns", 0),
                           ("comparable", False), ("exact_all_sources", 1),
                           ("proposal", 0), ("status", "empty")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                args = fixture()
                args[4]["cases"][0]["bm25_native256"][key] = value
                summarize(*args)

    def test_reject_aggregate_drift(self):
        args = fixture()
        args[4]["bm25_native256"]["totals"]["input"] += 1
        with self.assertRaises(ValueError):
            summarize(*args)

    def test_inconsistent_coverage(self):
        args = fixture()
        args[4]["cases"][0]["bm25_native256"]["sent"]["all_full"] = 0
        with self.assertRaises(ValueError):
            summarize(*args)

    def test_invalid_span_or_boolean_coordinate(self):
        for interval in (["a", 0, 11], ["a", False, 10], ["other", 0, 10]):
            with self.subTest(interval=interval), self.assertRaises(ValueError):
                args = fixture()
                args[3]["rows"][0]["bm25_native256"]["reader"]["sent"][0] = interval
                summarize(*args)

    def test_frozen_hash_and_input_validation(self):
        ids, native, score, trace, coverage, labelled = fixture()
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)

            def write(name, data):
                contents = json.dumps(data).encode()
                (directory / name).write_bytes(contents)
                return sha256(contents).hexdigest()

            ids_sha = write("ids.json", ids)
            score["frozen_sha256"] = write("native.json", native)
            write("native-coverage.json", score)
            coverage["trace_sha256"] = labelled["baseline_sha"] = write("trace.json", trace)
            write("coverage.json", coverage)
            capacity = dict(schema="v8-reader-capacity/7", input_cap=256, output_cap=48,
                            dataset=DATASET_SHA, reader=READER, baseline_sha=labelled["baseline_sha"],
                            rows=[dict(case_id=i) for i in ids])
            labelled["observation_sha"] = write("capacity-trace.json", capacity)
            write("labelled-turn-diagnostic.json", labelled)
            with patch.object(diagnostic, "DEV_IDS_SHA", ids_sha):
                self.assertEqual(run(directory, directory, directory / "ids.json")["answerable"], 44)
                write("trace.json", {**trace, "extra": 0})
                with self.assertRaises(ValueError):
                    run(directory, directory, directory / "ids.json")


if __name__ == "__main__":
    unittest.main()
