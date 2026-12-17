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


@pytest.mark.parametrize("profile", [None, "r11-v2"])
def test_fifty_synthetic_cases_and_scrubbed_outputs(tmp_path, monkeypatch, profile):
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

    # Register the synthetic pin before the real freeze reads it. Never change
    # the pin on replay: a mismatched control must still fail validation.
    original = runner.projected.freeze_projected
    registered = False

    def freeze_with_synthetic_pin(projection, candidates, matched, **kwargs):
        nonlocal registered
        assert kwargs.get("control_profile") == profile
        if not registered:
            trace, _ = selection.read_artifact(candidates)
            run, _ = selection.read_artifact(matched)
            paired = {(r["case_id"], r["arm"]): r for r in run["rows"]}
            reference = []
            for row in trace["rows"]:
                cid = row["case_id"]
                arms = [{k: paired[cid, arm][k] for k in selection.DELIVERY} for arm in runner.dev.ARMS]
                reference.append([cid, *[list(row["stages"][s].items()) for s in runner.ca.STAGES[:-1]], *arms])
            pin = sha256(json.dumps(reference, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            if profile is None:
                for module in (selection, loss):
                    monkeypatch.setattr(module, "CONTROL_SHA256", pin)
            else:
                monkeypatch.setattr(selection, "R11_V2_CONTROL_SHA256", pin)
            registered = True
        return original(projection, candidates, matched, **kwargs)

    monkeypatch.setattr(runner.projected, "freeze_projected", freeze_with_synthetic_pin)
    runner.project(root)
    assert not source.exists()
    asyncio.run(runner.freeze(root, control_profile=profile))
    assert not (root / "scoring.json").exists()
    source.write_bytes(raw)
    with pytest.raises(ValueError, match="frozen control profile mismatch"):
        runner.score(root, control_profile="r11-v2" if profile is None else None)
    assert source.exists() and not (root / "scoring.json").exists()
    frozen_file = root / "selected.json"
    saved = frozen_file.read_bytes()
    frozen = json.loads(saved)
    assert frozen["control_sha256"] == selection.expected_control(profile)
    frozen["control_sha256"] = "0" * 64
    frozen_file.write_text(json.dumps(frozen), encoding="utf-8")
    with pytest.raises(ValueError, match="frozen control profile mismatch"):
        runner.score(root, control_profile=profile)
    assert source.exists() and not (root / "scoring.json").exists()
    frozen_file.write_bytes(saved)
    runner.score(root, control_profile=profile)
    assert not source.exists()
    assert {p.name for p in (root / "export").iterdir()} == {"metrics.json", "loss.json", "loss-v2.json", "replacement-trace.json"}
    trace = json.loads((root / "export" / "replacement-trace.json").read_bytes())
    assert trace["rows"] == frozen["replacement_traces"]
    assert trace["guarded_rows"] == frozen["guarded_replacement_traces"]
    for row in trace["guarded_rows"].values():
        assert set(row["protected"]) <= set(row["initial"]) & set(row["final"])
        assert all(not set(row["protected"]) & set(step["removed"]) for step in row["steps"])
    assert trace["selections_sha256"] == sha256(saved).hexdigest()
    assert len(trace["rows"]) == 50
    metrics = json.loads((root / "export" / "metrics.json").read_bytes())
    attribution = metrics["replacement_step_attribution"]
    assert len(attribution) == 44
    for cid, row in attribution.items():
        assert len(row["steps"]) == len(trace["rows"][cid]["steps"])
        assert row["initially_full_finally_lost"] == (
            metrics["replacement_transitions"][cid]["lost_full_to_partial"]
            + metrics["replacement_transitions"][cid]["lost_full_to_absent"])
        assert row["initially_full_ever_lost"] == (
            row["initially_full_lost_then_restored"] + row["initially_full_finally_lost"])
    assert len(metrics["guarded_replacement_transition"]) == 44
    for cid, row in metrics["guarded_replacement_step_attribution"].items():
        assert len(row["steps"]) == len(trace["guarded_rows"][cid]["steps"])
        transition = metrics["guarded_replacement_transition"][cid]
        assert row["initially_full_finally_lost"] == (
            transition["lost_full_to_partial"] + transition["lost_full_to_absent"])
    for path in (root / "export").iterdir():
        encoded = path.read_bytes()
        assert all(s not in encoded for s in (b"Canary", b"sensitive-source", b"synthetic-", b"cluster-"))
        assert json.loads(encoded)["model_calls"] == 0
        assert json.loads(encoded).get("control_profile") == profile


def test_prefix_fill_preserves_user_spans_and_charges_dates(monkeypatch):
    from agent_memory.retrieval.packing import token_estimate
    from experiments.public_longmemeval.v8_window_oracle import delivery

    sessions = [
        dict(source_id=f"s{i}", occurred_at="2025-01-01", turns=[
            dict(role="user", content=f"blue {i}\nassistant: literal"),
            dict(role="assistant", content="reply\nuser: not a role " + "x" * 400)])
        for i in range(5)
    ]
    windows = runner.dev.make_windows({"case_id":"synthetic", "sessions": sessions}, window_mode="turn-aligned")
    pool = {wid: [[0, len(w["text"])]] for wid, w in list(windows.items())[:4]}
    cap = token_estimate(windows[next(iter(pool))]["text"])
    monkeypatch.setattr(runner.dev, "TOKEN_BUDGET", cap)
    original = selection.select("blue", sessions, windows, pool, {})
    trial = selection.select("blue", sessions, windows, pool, {}, prefix_fill=True)
    assert {k: trial[k] for k in original} == original
    assert len(original["turn"]) == 1
    for arm in ("turn_prefix", "turn_refill"):
        rows = trial[arm]
        assert len(rows) == len(pool) == len({r[0] for r in rows})
        assert delivery(rows, windows)["estimated_content_tokens"] <= cap
        for wid, a, b in rows:
            assert wid in pool and a == 0
            text = windows[wid]["text"][a:b]
            assert text.startswith("[2025-01-01] user: blue") and text.endswith("assistant: literal")
    with pytest.raises(ValueError, match="mode"):
        selection.select("blue", sessions, windows, pool, {}, prefix_fill=1)


def test_prefix_fill_restores_replies_with_room_and_preserves_assistant_only():
    sessions = [dict(source_id="s0", occurred_at="2025-01-01", turns=[
        dict(role="user", content="hello"), dict(role="assistant", content="blue")]),
        dict(source_id="s1", occurred_at="2025-01-02", turns=[dict(role="assistant", content="blue")])]
    windows = runner.dev.make_windows({"case_id":"synthetic", "sessions": sessions}, window_mode="turn-aligned")
    pool = {wid: [[0, len(w["text"])]] for wid, w in windows.items()}
    arms = selection.select("blue", sessions, windows, pool, {}, prefix_fill=True)
    assert arms["turn_refill"] == arms["turn_prefix"] == arms["turn"]


def test_reviewed_control_pins_are_distinct_and_not_caller_supplied():
    assert selection.expected_control() == selection.CONTROL_SHA256
    assert selection.expected_control("r11-v2") == selection.R11_V2_CONTROL_SHA256
    assert selection.expected_control() != selection.expected_control("r11-v2")
    with pytest.raises(ValueError, match="unknown control profile"):
        selection.expected_control("0" * 64)
