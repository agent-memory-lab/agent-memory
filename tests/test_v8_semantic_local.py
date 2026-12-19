import json

import pytest

from experiments.public_longmemeval import v8_semantic_local as local


def model_fixture(tmp_path):
    root = tmp_path / "model"
    root.mkdir()
    (root / "config.json").write_text("{}")
    (root / "model.safetensors").write_bytes(b"synthetic test fixture")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(dict(
        model_id="test/independent", revision="b" * 40,
        files={p.name: local.file_digest(p) for p in root.iterdir()})))
    return root, manifest, local.file_digest(manifest)


def limits():
    return dict(max_calls=100, max_input_tokens=10000, max_output_tokens=1000,
                max_input_per_request=100, max_output_per_request=8)


def test_model_manifest_rejects_modified_weights_and_extra_files(tmp_path):
    root, manifest, digest = model_fixture(tmp_path)
    assert local.verify_model_manifest(root, manifest, digest)["revision"] == "b" * 40
    (root / "extra").write_text("unexpected")
    with pytest.raises(ValueError, match="file set mismatch"):
        local.verify_model_manifest(root, manifest, digest)
    (root / "extra").unlink()
    (root / "model.safetensors").write_bytes(b"modified")
    with pytest.raises(ValueError, match="artifact digest mismatch"):
        local.verify_model_manifest(root, manifest, digest)


def test_calibration_reserves_budget_and_rejects_bad_judge():
    decisions = iter(row[-1] for row in local.CALIBRATION)
    remaining, report = local.calibrate(
        lambda *_: (next(decisions), 10, 1), lambda _: 10, limits())
    n = len(local.CALIBRATION)
    assert report == dict(cases=n, correct=n, input=n * 10,
                          output=n, reserved_output=n * 8)
    assert remaining["max_calls"] == 100 - n
    assert remaining["max_input_tokens"] == 10000 - n * 10
    assert remaining["max_output_tokens"] == 1000 - n * 8
    with pytest.raises(ValueError, match="calibration failed"):
        local.calibrate(lambda *_: ("incorrect", 10, 1), lambda _: 10, limits())
    calls = []
    with pytest.raises(ValueError):
        local.calibrate(lambda *_: calls.append(1), lambda _: 10,
                        {**limits(), "max_calls": n})
    assert calls == []


def test_offline_runner_freezes_predictions_before_label_access(tmp_path, monkeypatch):
    root, manifest, digest = model_fixture(tmp_path)
    decisions = iter(row[-1] for row in local.CALIBRATION)
    monkeypatch.setattr(local, "load_local_judge",
                        lambda _: (lambda *_: (next(decisions), 10, 1),
                                   lambda _: 10, {"torch": "test", "transformers": "test"}))
    observations = tmp_path / "trace.json"
    output = tmp_path / "report.json"
    data = tmp_path / "private-labels.json"
    order = []

    def reader(prepared, frozen, frozen_sha, model, trace, *, capture_predictions):
        assert capture_predictions and not data.exists()
        trace.write_text("{}")
        data.write_text("private reference")
        order.append("freeze")
        return (("case", "compact_native", "private prediction"),), "prediction-sha"

    def judge(prepared, frozen, frozen_sha, trace, observation_sha, labels, report, **kwargs):
        assert order == ["freeze"]
        assert observation_sha == local.file_digest(trace)
        assert kwargs["prediction_sha"] == "prediction-sha"
        assert labels.read_text() == "private reference"
        assert kwargs["max_calls"] == 100 - len(local.CALIBRATION)
        assert kwargs["arm_scope"] == "core4"
        order.append("judge")
        return {"totals": {}, "answer_accuracy": None}

    monkeypatch.setattr(local.cap, "run", reader)
    monkeypatch.setattr(local.cap, "judge_development_local", judge)
    result = local.run_local(None, None, "baseline", None, observations, data, output,
                             root, manifest, digest, arm_scope="core4", **limits())
    assert order == ["freeze", "judge"]
    assert result["offline_judge_config"]["manifest_sha"] == digest
    assert result["offline_judge_config"]["rubric_id"] == local.cap.JUDGE_RUBRIC
    assert result["offline_judge_config"]["arm_scope"] == "core4"
    assert result["offline_judge_config"]["evaluated_arms"] == list(local.cap.CORE_JUDGE_ARMS)
    assert "private prediction" not in output.read_text()
    assert "private reference" not in output.read_text()
    with pytest.raises(ValueError, match="fresh distinct outputs"):
        local.run_local(None, None, "baseline", None, observations, data, output,
                        root, manifest, digest, **limits())


def test_failed_calibration_never_runs_reader(tmp_path, monkeypatch):
    root, manifest, digest = model_fixture(tmp_path)
    monkeypatch.setattr(local, "load_local_judge",
                        lambda _: (lambda *_: ("incorrect", 10, 1),
                                   lambda _: 10, {}))
    monkeypatch.setattr(local.cap, "run", lambda *a, **k: pytest.fail("Reader called"))
    trace, output = tmp_path / "trace.json", tmp_path / "report.json"
    with pytest.raises(ValueError, match="calibration failed"):
        local.run_local(None, None, "baseline", None, trace, None, output,
                        root, manifest, digest, **limits())
    assert not trace.exists() and not output.exists()


def test_calibration_covers_category_specific_acceptance_and_rejection():
    assert len(local.CALIBRATION) == 12
    for category in ("knowledge-update", "single-session-preference"):
        assert {row[-1] for row in local.CALIBRATION if row[0] == category} == {
            "correct", "incorrect"}
    assert {row[-1] for row in local.CALIBRATION if row[-2]} == {"correct", "incorrect"}


def test_gguf_manifest_isolated_and_template(tmp_path):
    root = tmp_path / "gguf"
    root.mkdir()
    model = root / "model.gguf"
    model.write_bytes(b"synthetic gguf")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(dict(model_id="test/independent", revision="c" * 40,
        files={model.name: local.file_digest(model)})))
    digest = local.file_digest(manifest)
    assert local.verify_model_manifest(root, manifest, digest, backend="gguf")["revision"] == "c" * 40
    with pytest.raises(ValueError, match="invalid independent judge"):
        local.verify_model_manifest(root, manifest, digest)
    assert local.gguf_prompt("payload") == ("<|im_start|>system\n" + local.JUDGE_SYSTEM
        + "<|im_end|>\n<|im_start|>user\npayload<|im_end|>\n"
        + "<|im_start|>assistant\n<think>\n\n</think>\n\n")
    with pytest.raises(ValueError, match="reserved control token"):
        local.gguf_prompt("<|im_start|>")
    model.write_bytes(b"changed")
    with pytest.raises(ValueError, match="artifact digest mismatch"):
        local.verify_model_manifest(root, manifest, digest, backend="gguf")


def test_phi4_official_template_keeps_rubric_and_rejects_control_tokens():
    assert local.gguf_prompt("payload", "phi4-chat-v1") == (
        "<|im_start|>system<|im_sep|>" + local.JUDGE_SYSTEM + "<|im_end|>"
        "<|im_start|>user<|im_sep|>payload<|im_end|>"
        "<|im_start|>assistant<|im_sep|>")
    with pytest.raises(ValueError, match="reserved control token"):
        local.gguf_prompt("<|im_sep|>", "phi4-chat-v1")
    with pytest.raises(ValueError, match="unsupported"):
        local.gguf_prompt("payload", "unknown")
