"""Synthetic scoring projection tests; no real labels or model calls."""
from hashlib import sha256
import json

import pytest

from experiments.public_longmemeval import v8_projected_oracle as audit
from experiments.public_longmemeval.tests.test_v8_blind_projection import bundle
from experiments.public_longmemeval.tests.test_v8_projected_selection import replay


@pytest.fixture
def packet(replay):
    root, candidates, matched, digest, _ = replay
    manifest, _, records = audit.projection.load_blind_projection(root, manifest_sha256=digest)
    rows = [dict(case_id=cid, question_type="synthetic", abstention=False, unusable=0,
                 turns={"session-0000": [[6, 16]]}, answer_source_ids=["session-0000"],
                 source_clusters=["cluster-" + "a" * 64]) for cid in records]
    data = dict(schema="v8-development-scoring/1", dataset_sha256=audit.projection.DATASET_SHA256,
                development_ids_sha256=audit.projection.DEVELOPMENT_IDS_SHA256,
                blind_manifest_sha256=digest,
                prepared_manifest_sha256=manifest["prepared_manifest_sha256"], rows=rows)
    scoring = candidates.parent / "scoring.json"
    def seal():
        raw = json.dumps(data).encode("utf-8")
        scoring.write_bytes(raw)
        return sha256(raw).hexdigest()
    return manifest, records, data, scoring, seal


def test_score_projected_replay(replay, packet, monkeypatch):
    root, candidates, matched, digest, _ = replay
    manifest, records, data, scoring, seal = packet
    data["rows"][0]["abstention"] = True
    data["rows"][1]["unusable"] = 1
    data["rows"][2]["turns"] = {}
    frozen, _, _ = audit.projected.freeze_projected(root, candidates, matched, manifest_sha256=digest)
    selection_file = candidates.parent / "selected.json"
    selection_file.write_text(json.dumps(frozen), encoding="utf-8")
    def forbidden(*args, **kwargs):
        pytest.fail("legacy full-data reader called")
    monkeypatch.setattr(audit.oracle.dev, "pinned_inputs", forbidden)
    monkeypatch.setattr(audit.oracle.dev, "read_selected", forbidden)
    report = audit.audit_projected(root, candidates, matched, selection_file, scoring,
                                   manifest_sha256=digest, scoring_sha256=seal())
    assert report["cases"] == 47 and report["labelled_turns"] == 47
    assert report["excluded"] == {"abstention": 1, "unusable": 1, "missing": 1}
    assert report["metrics"]["native"]["case_macro"] == 1
    assert report["metrics"]["turn"]["vs_bm25"]["source_clusters"] == 1
    assert report["model_calls"] == 0 and report["answer_accuracy"] is None
    assert report["quality_acceptance"] is False


@pytest.mark.parametrize("change", ["foreign", "missing", "duplicate", "wrong_blind",
                                    "partial", "duplicate_span", "boolean", "cluster",
                                    "no_answer_source", "extra_field"])
def test_scoring_projection_rejects_bad_labels(replay, packet, change):
    _, _, _, digest, _ = replay
    manifest, records, data, scoring, seal = packet
    row = data["rows"][0]
    if change == "foreign":
        row["case_id"] = "foreign"
    elif change == "missing":
        data["rows"].pop()
    elif change == "duplicate":
        data["rows"].append(row)
    elif change == "wrong_blind":
        data["blind_manifest_sha256"] = "0" * 64
    elif change == "partial":
        row["turns"]["session-0000"] = [[6, 15]]
    elif change == "duplicate_span":
        row["turns"]["session-0000"].append([6, 16])
    elif change == "boolean":
        row["unusable"] = True
    elif change == "cluster":
        row["source_clusters"] = ["original-private-id"]
    elif change == "no_answer_source":
        row["answer_source_ids"] = []
    else:
        row["answer"] = "forbidden"
    with pytest.raises(ValueError):
        audit.load_scoring_projection(scoring, scoring_sha256=seal(), blind_sha256=digest,
                                      manifest=manifest, records=records)


def test_freeze_checked_before_scoring(replay, packet, monkeypatch):
    root, candidates, matched, digest, _ = replay
    _, _, _, scoring, seal = packet
    selections = candidates.parent / "bad.json"
    selections.write_text('{"rows": {}}', encoding="utf-8")
    def forbidden(*args, **kwargs):
        pytest.fail("scoring projection read before freeze verification")
    monkeypatch.setattr(audit, "load_scoring_projection", forbidden)
    with pytest.raises(ValueError, match="selection or input changed"):
        audit.audit_projected(root, candidates, matched, selections, scoring,
                              manifest_sha256=digest, scoring_sha256=seal())


def test_projected_complete_turn_groups_share_controls_and_score(replay, packet, monkeypatch):
    from experiments.public_longmemeval import v8_turn_groups as groups

    root, candidates, matched, digest, expected = replay
    _, _, _, scoring, seal = packet

    def forbidden(*args, **kwargs):
        pytest.fail("legacy full-prepared reader called")

    monkeypatch.setattr(audit.oracle.dev, "pinned_inputs", forbidden)
    monkeypatch.setattr(audit.oracle.dev, "read_selected", forbidden)
    control, traced, paired = audit.projected.freeze_projected(
        root, candidates, matched, manifest_sha256=digest)
    grouped, traced_groups, paired_groups = audit.projected.freeze_projected(
        root, candidates, matched, manifest_sha256=digest, complete_turn_groups=True)
    assert control["rows"] == expected
    assert traced_groups == traced and paired_groups == paired
    assert grouped["schema"] == "v8-projected-blind-turn-groups/1"
    assert grouped["group_selector_sha256"] == audit.oracle.sha(groups.__file__)
    for cid, arms in grouped["rows"].items():
        assert {name: arms[name] for name in expected[cid]} == expected[cid]
        assert arms.keys() - expected[cid].keys() == {"complete_turn", "complete_turn_first"}
    selected = candidates.parent / "grouped.json"
    selected.write_text(json.dumps(grouped), encoding="utf-8")
    report = audit.audit_projected(root, candidates, matched, selected, scoring,
                                   manifest_sha256=digest, scoring_sha256=seal(),
                                   complete_turn_groups=True)
    assert report["cases"] == 50
    for name in ("complete_turn", "complete_turn_first"):
        assert name in report["metrics"]
        assert "vs_bm25" in report["metrics"][name]
    assert report["answer_accuracy"] is None and not report["quality_acceptance"]

    monkeypatch.setattr(audit, "load_scoring_projection", forbidden)
    with pytest.raises(ValueError, match="selection or input changed"):
        audit.audit_projected(root, candidates, matched, selected, scoring,
                              manifest_sha256=digest, scoring_sha256=seal())
    grouped["group_selector_sha256"] = "0" * 64
    selected.write_text(json.dumps(grouped), encoding="utf-8")
    with pytest.raises(ValueError, match="selection or input changed"):
        audit.audit_projected(root, candidates, matched, selected, scoring,
                              manifest_sha256=digest, scoring_sha256=seal(),
                              complete_turn_groups=True)


@pytest.mark.parametrize("offset", [False, 0.0, -0.0])
def test_numeric_alias_rejected_before_scoring(replay, packet, monkeypatch, offset):
    root, candidates, matched, digest, _ = replay
    _, _, _, scoring, seal = packet
    frozen, _, _ = audit.projected.freeze_projected(root, candidates, matched, manifest_sha256=digest)
    span = next(span for arms in frozen["rows"].values()
                for spans in arms.values() for span in spans if span[1] == 0)
    span[1] = offset
    selected = candidates.parent / "numeric-alias.json"
    selected.write_text(json.dumps(frozen), encoding="utf-8")

    def forbidden(*args, **kwargs):
        pytest.fail("scoring accessed after a type-changing frozen artifact")

    monkeypatch.setattr(audit, "load_scoring_projection", forbidden)
    with pytest.raises(ValueError, match="selection or input changed"):
        audit.audit_projected(root, candidates, matched, selected, scoring,
                              manifest_sha256=digest, scoring_sha256=seal())


def test_frozen_comparison_ignores_object_key_order_not_value_type():
    expected = {"rows": {"case": {"turn": [["w", 0, 12]]}}, "schema": "test"}
    audit.oracle.verify_frozen({"schema": "test", "rows": expected["rows"]}, expected)
    with pytest.raises(ValueError, match="selection or input changed"):
        audit.oracle.verify_frozen({"schema": "test", "rows": {"case": {"turn": [["w", False, 12]]}}}, expected)


def test_historical_summary_gate_accepts_rounded_controls():
    metrics = {}
    for arm, (full, all_full, macro, recall, tokens) in audit.HISTORICAL_SUMMARY.items():
        metrics[arm] = dict(turns=full, all_full_cases=all_full,
                            case_macro=macro / 100, session_recall=recall / 100,
                            mean_estimated_tokens=tokens)
    for key in ("candidate_full", "whole_window_max"):
        metrics[key] = dict(turns=78, all_full_cases=43)
    metrics["turn"]["vs_bm25"] = dict(source_clusters=44, improved=7, regressed=2)
    report = dict(cases=44, labelled_turns=79, excluded={"abstention": 6}, metrics=metrics)
    audit.verify_historical_summary(report)
    # The published percentages are rounded, not exact binary floats.
    metrics["bm25"]["case_macro"] += 0.00004
    audit.verify_historical_summary(report)
    metrics["bm25"]["case_macro"] += 0.00002
    with pytest.raises(ValueError, match="bm25.case_macro"):
        audit.verify_historical_summary(report)


@pytest.mark.parametrize("change", ["cohort", "exclusion", "turns", "cluster", "upper_bound", "nan"])
def test_historical_summary_gate_rejects_drift(change):
    metrics = {}
    for arm, (full, all_full, macro, recall, tokens) in audit.HISTORICAL_SUMMARY.items():
        metrics[arm] = dict(turns=full, all_full_cases=all_full,
                            case_macro=macro / 100, session_recall=recall / 100,
                            mean_estimated_tokens=tokens)
    for key in ("candidate_full", "whole_window_max"):
        metrics[key] = dict(turns=78, all_full_cases=43)
    metrics["turn"]["vs_bm25"] = dict(source_clusters=44, improved=7, regressed=2)
    report = dict(cases=44, labelled_turns=79, excluded={"abstention": 6}, metrics=metrics)
    if change == "cohort":
        report["cases"] = 43
    elif change == "exclusion":
        report["excluded"] = {"unusable": 6}
    elif change == "turns":
        metrics["bm25"]["turns"] = 57
    elif change == "cluster":
        metrics["turn"]["vs_bm25"]["source_clusters"] = 43
    elif change == "upper_bound":
        metrics["whole_window_max"]["turns"] = 79
    else:
        metrics["native"]["session_recall"] = float("nan")
    with pytest.raises(ValueError, match="historical summary mismatch"):
        audit.verify_historical_summary(report)
