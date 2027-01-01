"""Synthetic job logs only. No model, dataset or network."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from itertools import product
import json
import unittest
from unittest.mock import patch

from experiments.public_longmemeval import v8_active_triage as t


def fixture():
    logs = []
    for i in range(50):
        key = f"case-{i:024x}"
        n = 2 if i < 35 else int(i < 44)
        visible = n - int(i == 4)
        arms = {}
        for name in t.ARMS:
            active = name == "active"
            probe = active and i in (0, 1, 2, 5, 6, 45)
            first = visible if name == "bm25_full" or i == 2 else min(1, visible)
            sent = n if probe and i in (0, 6) else first
            calls = 2 if active else 1
            status = "hypothesis" if n else "abstain"
            if active and i == 5:
                calls, sent, status = 1, 0, "partial"
            arms[name] = dict(status=status, state=("missing" if probe else "sufficient")
                              if active else "baseline", probes=int(probe), calls=calls,
                              input=10*calls, output=2*calls, scanned=20, ms=1.3*calls, retrieval_ms=.2,
                              initial_hits=first, initial_complete=int(0 < n == first),
                              sent_hits=sent, sent_complete=int(0 < n == sent),
                              cited_hits=sent, cited_complete=int(0 < n == sent), stop="private text")
        c = dict(case_id=key, arms=arms, abstain=n == 0, required=n, visible=visible)
        v = dict(bm25="no" if i == 0 else "yes", bm25_full="yes",
                 active={1:"no", 3:"unresolved", 5:"no_delivery", 6:"no"}.get(i, "yes"))
        logs.append((c, dict(case_id=key, verdicts=v)))
    return logs


def lines(rows):
    yield "unrelated private text"
    for c, _ in rows:
        yield "2026-12-25T08:11:21.1234567Z ACTIVE_COVERAGE " + json.dumps(c)
    for _, v in reversed(rows):
        yield "job\tstep\t2026-12-25T08:11:23Z ACTIVE_VERDICT " + json.dumps(v)


class TestTriage(unittest.TestCase):
    def test_pairing_and_evidence(self):
        result = t.analyze(lines(fixture()))
        self.assertNotIn("private", json.dumps(result))
        counts = result["counts"]
        self.assertEqual((counts["answerable"], counts["refusal"]), (44, 6))
        self.assertEqual(counts["probe_added_labels"], 2)
        self.assertEqual(counts["probe_no_label_gain"], 2)
        self.assertEqual(counts["probe_despite_complete"], 1)
        self.assertEqual(counts["probe_without_final_read"], 1)
        self.assertEqual(counts["probe_on_refusal"], 1)
        self.assertEqual(counts["visibility_limited"], 1)
        self.assertNotIn(f"case-{4:024x}", result["flags"]["premature_stop_candidate"])
        self.assertIn(f"case-{3:024x}", result["flags"]["premature_stop_candidate"])
        pair = result["pairs"]["active_minus_bm25"]["all"]
        self.assertEqual(pair["counts"], dict(repair=1, regression=3, unresolved=1, both_yes=45))
        self.assertEqual(pair["extra"]["input"], 490)
        self.assertEqual(pair["resolved_pairs"], dict(n=49, yes=dict(active=46, bm25=48), delta_pp=-200/49))
        self.assertEqual(pair["full_delta_pp"], dict(worst=-6, best=-4))
        same = result["pairs"]["active_minus_bm25_full"]["labels_added_same_judgement"]
        self.assertEqual((same["n"], same["extra"]["calls"]), (1, 1))
        self.assertEqual(result["pairs"]["bm25_full_minus_bm25"]["all"]["counts"]["repair"], 1)
        self.assertEqual(counts["active_no_delivery"], 1)
        self.assertEqual(counts["complete_but_rejected"], 1)

    def test_observed_envelope_distinguishes_unresolved_from_non_delivery(self):
        decisions = {
            "a": dict(bm25="yes", bm25_full="no", active="unresolved"),
            "b": dict(bm25="no", bm25_full="no_delivery", active="yes"),
            "c": dict(bm25="no_delivery", bm25_full="no", active="unresolved"),
            "d": dict(bm25="no", bm25_full="no_delivery", active="no"),
            "e": dict(bm25="yes", bm25_full="yes", active="no"),
        }
        result = t.observed_envelope(decisions, list(decisions))
        self.assertEqual(result, dict(n=5, any_yes=3, possible_any_yes=4,
                                      no_observed_yes=2, resolved_without_yes=1,
                                      unique_yes=dict(bm25=1, bm25_full=0, active=1)))
        self.assertEqual(t.observed_envelope(decisions, [])["any_yes"], 0)

    def test_initial_label_partition_and_envelope(self):
        result = t.analyze(lines(fixture()))
        envelope = result["observed_envelope"]
        self.assertEqual(envelope["all"]["any_yes"], 50)
        self.assertEqual(envelope["initial_label_complete"]["n"] +
                         envelope["initial_label_incomplete"]["n"], 44)
        pair = result["pairs"]["active_minus_bm25"]["initial_label_complete"]
        self.assertEqual(pair["n"], envelope["initial_label_complete"]["n"])

    def test_one_or_both_unresolved(self):
        rows = fixture()
        for i in (0, 3):
            rows[i][1]["verdicts"]["bm25"] = "unresolved"
        rows[1][1]["verdicts"]["active"] = "unresolved"
        pair = t.analyze(lines(rows))["pairs"]["active_minus_bm25"]["all"]
        self.assertEqual(pair["unresolved"], dict(by_arm=dict(active=2, bm25=2),
                                                  either=3, both=1, one_only=2))
        self.assertEqual(pair["resolved_pairs"]["n"], 47)
        self.assertEqual(pair["full_delta_pp"], dict(worst=-8, best=0))

    def test_all_verdict_combinations_and_empty_subset(self):
        coverage = {"k": fixture()[0][0]}
        possible = dict(yes=[1], no=[0], no_delivery=[0], unresolved=[0, 1])
        for a, b in product(possible, repeat=2):
            with self.subTest(active=a, bm25=b):
                verdicts = {"k": dict(active=a, bm25=b)}
                pair = t.compare(coverage, verdicts, ["k"], "active", "bm25")
                values = [100 * (x-y) for x, y in product(possible[a], possible[b])]
                self.assertEqual(pair["full_delta_pp"], dict(worst=min(values), best=max(values)))
                self.assertEqual(pair["resolved_pairs"]["n"], int(len(values) == 1))
                self.assertEqual(pair["resolved_pairs"]["delta_pp"], values[0] if len(values) == 1 else None)
        empty = t.compare(coverage, verdicts, [], "active", "bm25")
        self.assertIsNone(empty["full_delta_pp"])
        self.assertIsNone(empty["resolved_pairs"]["delta_pp"])

    def test_official_keys_and_cross_stage_seals(self):
        rows = fixture()
        ids = t.development()
        self.assertEqual(len(ids), 50)
        for key, (c, v) in zip(sorted(ids), rows, strict=True):
            c["case_id"] = v["case_id"] = key
        record = list(lines(rows))
        control = "ACTIVE_CONTROL " + json.dumps(dict(prediction_sha="f"*64, dataset=t.DATASET_SHA256))
        judged = control.replace("CONTROL", "RESULT")
        self.assertEqual(t.analyze(record + [control, judged], cohort=ids)["prediction_sha"], "f"*64)
        self.assertFalse(t.analyze(record + [control], True, cohort=ids)["judged"])
        for extra in ([], [control], [control, judged.replace("f"*64, "a"*64)]):
            with self.assertRaises(ValueError):
                t.analyze(record + extra, cohort=ids)
        with self.assertRaises(ValueError):
            t.analyze(record + [control, judged], cohort=set())

    def test_no_judge_yet(self):
        coverage = list(lines(fixture()))[:51]
        result = t.analyze(coverage, coverage_only=True)
        self.assertFalse(result["judged"])
        self.assertNotIn("diagnostic", result)
        self.assertNotIn("observed_envelope", result)
        self.assertNotIn("resolved_pairs", result["pairs"]["active_minus_bm25"]["all"])
        with self.assertRaises(ValueError):
            t.analyze(coverage)

    def test_reject_drift(self):
        rows = fixture()
        raw = list(lines(rows))
        for bad in [raw[2:], raw[:-1], raw + [raw[1]], raw + [raw[-1]],
                    raw[:-1] + [raw[-1].replace("case-0", "case-f")]]:
            with self.assertRaises(ValueError):
                t.analyze(bad)
        for name, value in (("abstain", True), ("required", 9), ("visible", 0)):
            with self.assertRaises(ValueError):
                t.analyze(lines([(dict(rows[0][0], **{name:value}), rows[0][1])] + rows[1:]))
        rows[0][1]["verdicts"]["active"] = "private text"
        with self.assertRaises(ValueError):
            t.analyze(lines(rows))

    def test_malformed_cli_never_echoes_input(self):
        output, err = StringIO(), StringIO()
        with patch("sys.stdin", StringIO("ACTIVE_COVERAGE private text\n")), \
             redirect_stdout(output), redirect_stderr(err):
            self.assertEqual(t.main([]), 2)
        self.assertFalse(output.getvalue())
        self.assertNotIn("private", err.getvalue())


if __name__ == "__main__":
    unittest.main()
