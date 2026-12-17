"""Synthetic cases only. Exercise the real oracle-to-diagnostic boundary."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from experiments.public_longmemeval import v8_loss_report as loss
from experiments.public_longmemeval import v8_window_oracle as oracle
from experiments.public_longmemeval.public_retrieval import sha, stable


def case(*, pool=2, bound=2, full=1, partial=0, outcome="feasible_but_incomplete"):
    return dict(case_id="a", question_type="knowledge-update", outcome=outcome, turns=2, candidate_full=pool,
                whole_window_max=bound, native_partial=partial, scores={
                    "native": dict(full=full, tokens=50), "bm25": dict(full=2),
                    "turn": dict(full=bound)})


def receipt(**kw):
    return dict(receipt_sha256="a" * 64, **kw)


class LossTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / "report.json"
        self.sidecar = self.root / "checks.json"
        self.rows = {"schema": loss.SCHEMAS[0], "split": "development",
                     "dataset_sha256": loss.DATASET_SHA256, "control_sha256": loss.CONTROL_SHA256,
                     "model_calls": 0, "cases": 1, "labelled_turns": 2, "excluded": {"abstention": 1},
                     "per_case": [case()], "quality_acceptance": False, "answer_accuracy": None}
        self.enterContext(patch.object(loss, "_development_ids", return_value={"a", "b"}))

    def diagnose(self, checks=None):
        self.source.write_text(json.dumps(self.rows), encoding="utf-8")
        options = dict(oracle_sha256=sha(self.source))
        if checks is not None:
            packet = dict(schema="v8-native-case-checks/1", arm="native", split="development",
                          oracle_sha256=sha(self.source), rows=checks)
            self.sidecar.write_text(json.dumps(packet), encoding="utf-8")
            options.update(checks=self.sidecar, checks_sha256=sha(self.sidecar))
        return loss.diagnose(self.source, **options)

    def test_missing_candidate_is_not_counted_twice(self):
        self.rows["per_case"] = [case(pool=1, bound=1, outcome="missing_candidate")]
        report = self.diagnose()
        self.assertEqual(report["first_failure"], {"L1": 1, "no_observed_failure": 1})
        self.assertEqual(report["layers"]["L2"], dict(passed=0, observed=0, unknown=1))
        self.assertEqual(report["end_to_end"], dict(passed=0, observed=0, unknown=2))

    def test_selection_is_not_reader_delivery(self):
        self.rows.update(schema=loss.SCHEMAS[1], per_case=[case(partial=1)])
        report = self.diagnose({"a": receipt(answer_correct=False)})
        row, excluded = report["per_case"]
        self.assertEqual(row["first_failed_layer"], "L2")
        self.assertEqual(row["failed_layers"], ["L2"])
        self.assertIn("feasible_selection_gap", row["reasons"])
        self.assertIn("partial_selected_turn", row["reasons"])
        self.assertEqual(row["question_type"], "knowledge-update")
        self.assertEqual(report["comparisons"]["turn_minus_native"]["improved"], 1)
        self.assertEqual(report["comparisons"]["native_minus_bm25"]["regressed"], 1)
        self.assertEqual(row["evidence"]["native_minus_bm25"], -1)
        self.assertEqual(row["evidence"]["turn_minus_native"], 1)
        self.assertTrue(excluded["abstention"])
        for layer in ("L0", "L3", "L4", "L5"):
            self.assertIsNone(row["layers"][layer])

    def test_whole_window_limit_is_not_an_excerpt_upper_bound(self):
        self.rows["per_case"] = [case(bound=1, outcome="whole_windows_over_budget")]
        self.assertEqual(self.diagnose()["reasons"], {"whole_window_limit": 1})
        self.rows["per_case"] = [case(bound=1, full=2, outcome="native_complete")]
        self.assertEqual(self.diagnose()["layers"]["L2"]["passed"], 1)

    def test_one_first_failure_and_concurrent_reasons(self):
        self.rows["per_case"] = [case(pool=1, bound=1, full=0, outcome="missing_candidate")]
        report = self.diagnose({
            "a": receipt(storage_matches=False, delivery_matches=False, reading_correct=True,
                         answer_correct=False, refused=True, unauthorized_delivery=True),
            "b": receipt(refused=True, answer_correct=True),
        })
        first = report["per_case"][0]
        self.assertEqual(first["failed_layers"], ["L0", "L1", "L2", "L3", "L5"])
        self.assertEqual(first["first_failed_layer"], "L0")
        self.assertIn("unauthorized_delivery", first["reasons"])
        self.assertEqual(report["end_to_end"], dict(passed=1, observed=2, unknown=0))
        self.assertEqual(report["refusals"], {"wrong_refusal": 1, "correct_refusal": 1})

    def test_reader_errors_and_disputed_judgments_do_not_infer_reasoning_errors(self):
        for facts in (dict(reading_correct=False), dict(reading_correct=True, judge_disputed=True)):
            report = self.diagnose({"a": receipt(answer_correct=False, **facts),
                                    "b": receipt(refused=False)})
            self.assertIsNone(report["per_case"][0]["layers"]["L5"])
            self.assertEqual(report["refusals"]["missed_refusal"], 1)
            self.assertEqual(report["end_to_end"]["observed"], int(not facts.get("judge_disputed")))

    def test_reject_mixed_exclusions_duplicate_foreign_cases_and_wrong_identity(self):
        for change in (dict(split="holdout"), dict(control_sha256="0" * 64), dict(cases=True),
                       dict(excluded={"missing": 1}), dict(per_case=[case(), case()]),
                       dict(per_case=[dict(case(), case_id="foreign")]),
                       dict(per_case=[case(pool=False)]), dict(per_case=[case(bound=3)]),
                       dict(per_case=[case(outcome="native_complete")]), dict(labelled_turns=1)):
            with self.subTest(change=change), patch.dict(self.rows, change), self.assertRaises(ValueError):
                self.diagnose()

    def test_pin_and_observation_contract(self):
        for bad in ({"foreign": receipt(refused=False)}, {"a": receipt(refused=0)},
                    {"a": receipt(answer="raw")}, {"a": {"answer_correct": True}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.diagnose(bad)
        self.diagnose({"a": receipt(reading_correct=True)})
        old = sha(self.source)
        self.source.write_bytes(self.source.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "digest"):
            loss.diagnose(self.source, oracle_sha256=old)
        with self.assertRaisesRegex(ValueError, "identity"):
            loss.diagnose(self.source, oracle_sha256=sha(self.source),
                          checks=self.sidecar, checks_sha256=sha(self.sidecar))
        self.source.write_bytes(b'{"cases":1,"cases":1}')
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            loss.diagnose(self.source, oracle_sha256=sha(self.source))


    def test_v2_separates_feasibility_and_selection(self):
        report = loss.reclassify_selection_only(self.diagnose())
        row = report["per_case"][0]
        self.assertEqual(report["schema"], "v8-native-loss-report/2")
        self.assertTrue(row["layers"]["L2"])
        self.assertFalse(row["layers"]["L3"])
        self.assertEqual(row["first_failed_layer"], "L3")
        self.assertIsNone(row["reader_delivery_verified"])

    def test_v2_whole_window_limit_does_not_prove_excerpt_infeasibility(self):
        self.rows["per_case"] = [case(bound=1, outcome="whole_windows_over_budget")]
        row = loss.reclassify_selection_only(self.diagnose())["per_case"][0]
        self.assertFalse(row["whole_window_feasible"])
        self.assertIsNone(row["layers"]["L2"])
        self.assertIsNone(row["layers"]["L3"])
        self.rows["per_case"] = [case(bound=1, full=2, outcome="native_complete")]
        row = loss.reclassify_selection_only(self.diagnose())["per_case"][0]
        self.assertTrue(row["layers"]["L2"])
        self.assertTrue(row["selection_complete"])
        self.assertIsNone(row["layers"]["L3"])

    def test_v2_concurrent_candidate_and_selection_loss(self):
        self.rows["per_case"] = [case(pool=1, bound=1, full=0, outcome="missing_candidate")]
        row = loss.reclassify_selection_only(self.diagnose())["per_case"][0]
        self.assertEqual(row["failed_layers"], ["L1", "L3"])
        self.assertIsNone(row["layers"]["L2"])
        self.rows["per_case"] = [case(pool=1, bound=1, full=1, outcome="missing_candidate")]
        row = loss.reclassify_selection_only(self.diagnose())["per_case"][0]
        self.assertEqual(row["failed_layers"], ["L1"])

    def test_v2_rejects_unbound_observations(self):
        with self.assertRaisesRegex(ValueError, "selection-only"):
            loss.reclassify_selection_only(self.diagnose({"a": receipt(delivery_matches=True)}))


class OracleIntegrationTests(unittest.TestCase):
    def test_only_neutral_development_ids_needed(self):
        self.assertEqual(len(loss._development_ids()), 50)

    def test_real_oracle_output_and_cli_no_raw_text_or_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data, selections = root / "data", root / "selections"
            cid = "case-" + stable("synthetic")[:24]
            turn = dict(role="user", content="Never export this text")
            raw = dict(question_id="synthetic", haystack_sessions=[[dict(turn, has_answer=True)]])
            data.write_text(json.dumps([raw]), encoding="utf-8")
            sessions = [dict(source_id="session-0000", occurred_at="2025-01-01", turns=[turn])]
            record = dict(case_id=cid, sessions=sessions)
            windows = oracle.dev.make_windows(record, window_mode="turn-aligned")
            wid, = windows
            entire = [[wid, 0, len(windows[wid]["text"])]]
            whole = oracle.delivery(entire, windows)
            clipped = oracle.delivery([[wid, 0, len(windows[wid]["text"]) - 1]], windows)
            frozen = dict(rows={cid: {"turn": entire}}, prepared_manifest_sha256="manifest",
                          control_sha256=loss.CONTROL_SHA256)
            selections.write_text(json.dumps(frozen), encoding="utf-8")
            gold = dict(split="development", question_type="synthetic", abstention=False,
                        answer_source_ids=["session-0000"], original_source_map={"s": ["session-0000"]})
            traced = {cid: dict(stages=dict(reranked_exact=whole["window_spans"],
                                            delivered_exact=clipped["window_spans"]))}
            paired = {(cid, arm): row for arm, row in zip(oracle.dev.ARMS, (whole, clipped), strict=True)}
            with (patch.object(oracle, "freeze", return_value=(frozen, traced, paired)),
                  patch.object(oracle, "DATASET_SHA256", sha(data)),
                  patch.object(oracle.dev, "pinned_inputs", return_value=({cid}, "manifest")),
                  patch.object(oracle.dev, "read_selected", side_effect=[{cid: gold}, {cid: record}])):
                artifact = oracle.audit(root, None, None, data, selections)
            source, dest = root / "oracle.json", root / "out.json"
            oracle.dev.write_new(source, artifact)
            data.unlink()
            selections.unlink()
            args = ["--oracle", str(source), "--oracle-sha256", sha(source), "--output", str(dest)]
            with (patch.object(loss, "_development_ids", return_value={cid}),
                  patch.object(loss, "DATASET_SHA256", artifact["dataset_sha256"]),
                  contextlib.redirect_stdout(io.StringIO())):
                loss.main(args)
                with self.assertRaises(FileExistsError):
                    loss.main(args)
            output = dest.read_text(encoding="utf-8")
            self.assertNotIn(turn["content"], output)
            self.assertEqual(json.loads(output)["first_failure"], {"L2": 1})
