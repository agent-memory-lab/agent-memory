"""Development-only replay integration; no official data or model calls."""
from hashlib import sha256
import json

import pytest

from experiments.public_longmemeval import v8_projected_selection as projected
from experiments.public_longmemeval import v8_selection as selection
from experiments.public_longmemeval.tests.test_v8_blind_projection import bundle


@pytest.fixture
def replay(bundle, monkeypatch):
    root, queries, corpus, manifest, seal = bundle
    # Make rank and turn arms genuinely differ, rather than checking a single
    # candidate where every policy necessarily returns the same window.
    for record in corpus:
        record["sessions"].extend([
            dict(source_id="session-0001", occurred_at="2025-01-02",
                 turns=[dict(role="assistant", content="Other noise.")]),
            dict(source_id="session-0002", occurred_at="2025-01-03",
                 turns=[dict(role="user", content="When the project ended.")]),
        ])
    digest = seal()
    trace_rows, matched_rows, reference = [], [], []
    expected = {}
    for query, record in zip(queries, corpus, strict=True):
        cid = query["case_id"]
        windows = selection.dev.make_windows(record, window_mode="turn-aligned")
        pool = {wid: [[0, len(w["text"])]] for wid, w in windows.items()}
        delivery = selection.dev.evidence_result(
            [dict(text=w["text"], source_ids=[wid]) for wid, w in windows.items()],
            windows, selection.token_estimate)
        stages = {s: pool.copy() for s in selection.ca.STAGES}
        trace_rows.append(dict(case_id=cid, stages=stages, delivery=delivery))
        matched_rows.extend(dict(delivery, case_id=cid, arm=arm) for arm in selection.dev.ARMS)
        reference.append([cid, *[list(pool.items()) for _ in selection.ca.STAGES[:-1]],
                          delivery, delivery])
        expected[cid] = selection.select(query["question"], record["sessions"], windows, pool, pool)
    control_hash = sha256(json.dumps(reference, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    monkeypatch.setattr(selection, "CONTROL_SHA256", control_hash)
    info = dict(split="development", window_mode="turn-aligned", cases=50,
                prepared_manifest_sha256=manifest["prepared_manifest_sha256"],
                dataset_revision=selection.DATASET_REVISION, dataset_sha256=selection.DATASET_SHA256,
                estimated_content_token_cap=selection.dev.TOKEN_BUDGET, item_limit=selection.dev.ITEM_LIMIT,
                window_token_cap=selection.dev.CHUNK_BUDGET, model_calls=0, model_tokens=0,
                model_api_cost_usd=0, core_identity=dict(git_revision="synthetic"))
    trace = dict(info, protocol=selection.ca.PROTOCOL, rows=trace_rows,
                 runner_sha256=selection.sha(selection.ca.__file__))
    matched = dict(info, protocol=selection.dev.ALIGNED_PROTOCOL, rows=matched_rows,
                   runner_sha256=selection.sha(selection.dev.__file__))
    # Keep replay controls outside the strictly four-file blind bundle.
    controls = root.parent / (root.name + "-controls")
    controls.mkdir()
    candidates, comparison = controls / "candidates.json", controls / "matched.json"
    candidates.write_text(json.dumps(trace), encoding="utf-8")
    comparison.write_text(json.dumps(matched), encoding="utf-8")
    return root, candidates, comparison, digest, expected


def test_projected_freeze_matches_existing_arms_and_binds_digest(replay, monkeypatch):
    root, candidates, matched, digest, expected = replay
    def forbidden(*args, **kwargs):
        pytest.fail("legacy full-prepared reader accessed")
    monkeypatch.setattr(selection.dev, "pinned_inputs", forbidden)
    monkeypatch.setattr(selection.dev, "read_selected", forbidden)
    frozen, traced, paired = projected.freeze_projected(root, candidates, matched, manifest_sha256=digest)
    assert frozen["rows"] == expected
    assert all(arms["rank"] != arms["turn"] for arms in frozen["rows"].values())
    assert len(traced) == 50 and len(paired) == 100
    assert frozen["projection_manifest_sha256"] == digest
    assert frozen["projection_runner_sha256"] == selection.sha(projected.__file__)
    assert frozen["selector_sha256"] == selection.sha(selection.__file__)
    assert projected.freeze_projected(root, candidates, matched, manifest_sha256=digest)[0] == frozen


@pytest.mark.parametrize("change", ["manifest", "pool", "runner", "lineage"])
def test_projected_freeze_rejects_mismatch_before_select(replay, monkeypatch, change):
    root, candidates, matched, digest, _ = replay
    if change == "manifest":
        digest = "0" * 64
    else:
        trace = json.loads(candidates.read_text(encoding="utf-8"))
        if change == "pool":
            trace["rows"][0]["stages"]["reranked_exact"] = {}
        elif change == "runner":
            trace["runner_sha256"] = "0" * 64
        else:
            trace["prepared_manifest_sha256"] = "0" * 64
        candidates.write_text(json.dumps(trace), encoding="utf-8")
    def forbidden(*args, **kwargs):
        pytest.fail("selection ran before input checks")
    monkeypatch.setattr(selection, "select", forbidden)
    with pytest.raises(ValueError):
        projected.freeze_projected(root, candidates, matched, manifest_sha256=digest)
