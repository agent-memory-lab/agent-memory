"""V8 protocol checks run without downloading any dataset or loading a model."""

import json
import shutil

import pytest

from experiments.public_longmemeval import v8_preflight as check


def _load(path):
    return json.loads(path.read_bytes())


def test_protocol_only_summary_keeps_materials_and_acceptance_open(capsys):
    assert check.main([]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["protocol_verified"]
    assert report["cohorts"] == {"development": 50, "holdout": 450, "smoke": 10}
    assert set(report["input_hashes"].values()) == {"not_supplied"}
    assert not report["input_hashes_verified"] and not report["quality_acceptance"]
    assert check.main(["--require-inputs"]) == 2
    assert json.loads(capsys.readouterr().out) == report


@pytest.mark.parametrize("change", ["missing", "damaged", "repinned"])
def test_missing_altered_or_self_certified_protocol_fails(tmp_path, capsys, change):
    directory = shutil.copytree(check.PROTOCOL_DIR, tmp_path / "copy")
    target = directory / "holdout.case-ids.json"
    if change == "missing":
        target.unlink()
    else:
        target.write_bytes(b'["secret-case"]')
    if change == "repinned":
        path = directory / "manifest.json"
        manifest = _load(path)
        manifest["artifacts"][target.name] = check.sha(target)
        path.write_bytes(json.dumps(manifest).encode())
    assert check.main(["--protocol", str(directory)]) == 2
    captured = capsys.readouterr()
    assert "secret-case" not in captured.out and not captured.err
    assert not json.loads(captured.out)["protocol_verified"]


@pytest.mark.parametrize("change", ["overlap", "unrelated", "order", "alias", "duplicate"])
def test_cohort_membership_and_neutral_mapping_are_independently_checked(change):
    split = _load(check.PROTOCOL_DIR / "split.json")
    lists = {name: _load(check.PROTOCOL_DIR / f"{name}.case-ids.json") for name in check.COUNTS}
    if change in ("overlap", "unrelated"):
        dst, src = ("holdout", "development") if change == "overlap" else ("smoke", "holdout")
        for group in (split, lists):
            group[dst][0] = group[src][0]
    elif change == "order":
        lists["development"].reverse()
    elif change == "alias":
        lists["development"][0] = split["development"][0]
    else:
        for group in (split, lists):
            group["holdout"][1] = group["holdout"][0]
    with pytest.raises(ValueError):
        check._validate_split(split, lists)


def test_extra_artifacts_are_digest_only_and_require_independent_pins(tmp_path, capsys):
    path = tmp_path / "sensitive-name"
    path.write_bytes(b"unparsed case-123 raw answer")
    pin = check.sha(path)
    options = ["--candidates", str(path), "--candidates-sha256", pin]
    for flags in (options[:2], options[2:], ["--ledger", str(path), "--ledger-sha256", "0" * 64],
                  ["--data", str(path)], ["--prepared", str(tmp_path)]):
        assert check.main(flags) == 2
        captured = capsys.readouterr()
        assert "sensitive-name" not in captured.out and not captured.err
        assert "invalid" in json.loads(captured.out)["input_hashes"].values()
    assert check.main(options) == 0
    output = capsys.readouterr().out
    assert "case-" not in output and "raw answer" not in output and pin not in output
    report = json.loads(output)
    assert report["input_hashes"]["candidates"] == "verified"
    assert not report["input_hashes_verified"]
    path.write_bytes(b"changed")
    assert check.main(options) == 2


def test_all_hashes_matching_does_not_accept_quality_or_open_labels(tmp_path, monkeypatch, capsys):
    # Synthetic pins for the optional material checks only. No evaluator file exists.
    raw = tmp_path / "data"
    raw.write_bytes(b"non-json bytes")
    manifest = {"protocol": "fixture", "dataset_revision": "test", "dataset_sha256": check.sha(raw),
                "dataset_bytes": raw.stat().st_size, "artifacts": {}}
    for name in check.BLIND_FILES:
        item = tmp_path / name
        item.write_bytes(name.encode())
        manifest["artifacts"][name] = check.sha(item)
    (tmp_path / "manifest.json").write_bytes(json.dumps(manifest).encode())
    monkeypatch.setattr(check, "verify_protocol", lambda _: manifest)
    monkeypatch.setattr(check, "DATASET_SHA256", manifest["dataset_sha256"])
    options = ["--data", str(raw), "--prepared", str(tmp_path), "--require-inputs"]
    for name in ("ledger", "candidates"):
        item = tmp_path / name
        item.write_bytes(name.encode())
        options += [f"--{name}", str(item), f"--{name}-sha256", check.sha(item)]
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert check.main(options) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["input_hashes_verified"] and report["model_calls"] == 0
    assert not report["historical_controls_reproduced"] and not report["quality_acceptance"]
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    (tmp_path / "queries.jsonl").write_bytes(b"changed")
    assert check.main(options) == 2
    assert json.loads(capsys.readouterr().out)["input_hashes"]["blind"] == "invalid"
