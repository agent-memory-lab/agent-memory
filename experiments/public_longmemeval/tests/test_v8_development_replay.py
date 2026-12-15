"""Synthetic exercise of the isolated development-only workflow."""
import asyncio
from hashlib import sha256
import json

import pytest

from experiments.public_longmemeval import v8_development_replay as runner
from experiments.public_longmemeval import v8_loss_report as loss
from experiments.public_longmemeval import v8_selection as selection


def test_only_selected_objects_are_decoded(monkeypatch):
    selected = "case-" + runner.public.stable("synthetic")[:24]
    rows = [dict(question_id="foreign", content='{"quoted":true}'), dict(
        data=[{"content": "nested } { \""}], question_id="synthetic")]
    original = json.loads

    def decode(raw):
        if raw.startswith(b"{"):
            assert b"foreign" not in raw
        return original(raw)

    monkeypatch.setattr(runner.json, "loads", decode)
    assert list(runner.selected_records(json.dumps(rows).encode(), {selected})) == [(selected, rows[1])]
    with pytest.raises(ValueError, match="duplicate"):
        list(runner.selected_records(json.dumps(rows + rows).encode(), {selected}))


def test_fifty_synthetic_cases_and_scrubbed_outputs(tmp_path, monkeypatch):
    data, ids = [], []
    for i in range(50):
        qid = f"synthetic-{i}" + ("_abs" if i >= 44 else "")
        ids.append("case-" + runner.public.stable(qid)[:24])
        data.append(dict(question_id=qid, question="CanaryPrompt blue?", question_type="multi-session",
                         question_date="2025/01/03 00:00", answer_session_ids=["sensitive-source"],
                         haystack_session_ids=["sensitive-source"], haystack_dates=["2025/01/02 00:00"],
                         haystack_sessions=[[dict(role="user", content=f"CanaryBody blue {j}.", has_answer=i < 44)
                                             for j in range(2 if i < 35 else 1)]]))
    raw = json.dumps(data).encode()
    root = tmp_path / "run"
    root.mkdir()
    source = root / runner.SOURCE
    source.write_bytes(raw)
    for module in (runner.public, selection, runner.blind, loss):
        monkeypatch.setattr(module, "DATASET_SHA256", sha256(raw).hexdigest())
    protocol = tmp_path / "synthetic"
    protocol.mkdir()
    runner.dev.write_new(protocol / runner.IDS, ids)
    digest = runner.public.sha(protocol / runner.IDS)
    monkeypatch.setattr(runner.blind, "DEVELOPMENT_IDS_SHA256", digest)
    runner.dev.write_new(protocol / "manifest.json", {"artifacts": {runner.IDS: digest}})
    for module in (runner, selection, loss):
        monkeypatch.setattr(module, "PROTOCOL_DIR", protocol)
        monkeypatch.setattr(module, "MANIFEST_SHA256", runner.public.sha(protocol / "manifest.json"))

    # The test's own control digest is scoped to this fixture, never a production override.
    original = selection.controls

    def synthetic_controls(trace, run, cohort, manifest):
        paired = {(r["case_id"], r["arm"]): r for r in run["rows"]}
        reference = []
        for row in trace["rows"]:
            cid = row["case_id"]
            arms = [{k: paired[cid, arm][k] for k in selection.DELIVERY} for arm in runner.dev.ARMS]
            reference.append([cid, *[list(row["stages"][s].items()) for s in runner.ca.STAGES[:-1]], *arms])
        digest = sha256(json.dumps(reference, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        for module in (selection, loss):
            monkeypatch.setattr(module, "CONTROL_SHA256", digest)
        return original(trace, run, cohort, manifest)

    monkeypatch.setattr(selection, "controls", synthetic_controls)
    runner.project(root)
    assert not source.exists()
    asyncio.run(runner.freeze(root))
    assert not (root / "scoring.json").exists()
    source.write_bytes(raw)
    runner.score(root)
    assert not source.exists()
    assert {p.name for p in (root / "export").iterdir()} == {"metrics.json", "loss.json"}
    for path in (root / "export").iterdir():
        encoded = path.read_bytes()
        assert all(s not in encoded for s in (b"Canary", b"sensitive-source", b"synthetic-", b"cluster-"))
        assert json.loads(encoded)["model_calls"] == 0
