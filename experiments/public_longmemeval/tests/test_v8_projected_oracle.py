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


def test_projected_numeric_type_tamper_precedes_scoring(replay, packet, monkeypatch):
    root, candidates, matched, digest, _ = replay
    _, _, _, scoring, seal = packet
    frozen, _, _ = audit.projected.freeze_projected(root, candidates, matched, manifest_sha256=digest)
    first = next(iter(frozen["rows"].values()))["turn"][0]
    assert first[1] == 0
    first[1] = False
    path = candidates.parent / "changed.json"
    path.write_text(json.dumps(frozen), encoding="utf-8")

    def forbidden(*args, **kwargs):
        pytest.fail("scoring read after a coordinate changed type")

    monkeypatch.setattr(audit, "load_scoring_projection", forbidden)
    with pytest.raises(ValueError, match="selection or input changed"):
        audit.audit_projected(root, candidates, matched, path, scoring,
                              manifest_sha256=digest, scoring_sha256=seal())


def test_joint_projected_arms_and_default_controls(replay, packet, monkeypatch):
    root, candidates, matched, digest, expected = replay
    _, _, _, scoring, seal = packet
    options = dict(han_turns=True, ordered_turns=True, turn_groups=True)
    frozen, _, _ = audit.projected.freeze_projected(
        root, candidates, matched, manifest_sha256=digest, **options)
    assert len(frozen["rows"]) == 50
    added = {"complete_turn", "complete_turn_first", "turn_ordered", "turn_han", "turn_han_ordered"}
    for cid, rows in frozen["rows"].items():
        assert set(rows) == set(expected[cid]) | added
        assert {key: rows[key] for key in expected[cid]} == expected[cid]
    path = candidates.parent / "joint.json"
    path.write_text(json.dumps(frozen), encoding="utf-8")
    with pytest.raises(ValueError, match="selection or input changed"):
        audit.audit_projected(root, candidates, matched, path, scoring,
                              manifest_sha256=digest, scoring_sha256=seal())
    report = audit.audit_projected(root, candidates, matched, path, scoring,
                                   manifest_sha256=digest, scoring_sha256=seal(), **options)
    assert report["cases"] == 50
    assert report["model_calls"] == 0 and report["quality_acceptance"] is False
    assert all(report["metrics"][arm]["order"]["strict_full"] == 50 for arm in added)
