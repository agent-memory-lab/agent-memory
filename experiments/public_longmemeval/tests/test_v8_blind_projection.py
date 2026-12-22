"""Synthetic-only tests: no official corpus, labels, or model calls."""
from hashlib import sha256
import json

import pytest

from experiments.public_longmemeval import v8_blind_projection as projection


def _dump(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    return sha256(path.read_bytes()).hexdigest()


def _lines(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    ids = [f"case-{i:024x}" for i in range(50)]
    ids_hash = _dump(tmp_path / "development.case-ids.json", ids)
    monkeypatch.setattr(projection, "DEVELOPMENT_IDS_SHA256", ids_hash)
    queries = [dict(case_id=cid, question="When?", question_date="2026-01-01") for cid in ids]
    corpus = [dict(case_id=cid, sessions=[dict(source_id="session-0000", occurred_at="2025-01-01",
                   turns=[dict(role="user", content="Synthetic.")])]) for cid in ids]
    manifest = dict(schema="v8-development-blind/1", dataset_sha256=projection.DATASET_SHA256,
                    prepared_manifest_sha256="a" * 64, source_artifacts=projection.SOURCE_ARTIFACTS,
                    artifacts={"development.case-ids.json": ids_hash})

    def seal():
        manifest["artifacts"]["queries.jsonl"] = _lines(tmp_path / "queries.jsonl", queries)
        manifest["artifacts"]["corpus.jsonl"] = _lines(tmp_path / "corpus.jsonl", corpus)
        return _dump(tmp_path / "manifest.json", manifest)

    return tmp_path, queries, corpus, manifest, seal


def test_valid_projection(bundle):
    root, queries, corpus, manifest, seal = bundle
    actual, q, c = projection.load_blind_projection(root, manifest_sha256=seal())
    assert actual == manifest and list(q.values()) == queries and list(c.values()) == corpus


@pytest.mark.parametrize("change", ["foreign", "duplicate", "missing", "label", "turn-label", "source-id"])
def test_reject_malformed_cohort_even_if_manifest_repinned(bundle, change):
    root, queries, corpus, _, seal = bundle
    if change == "foreign":
        queries[0]["case_id"] = "case-" + "f" * 24
    elif change == "duplicate":
        queries.append(queries[0])
    elif change == "missing":
        corpus.pop()
    elif change == "label":
        queries[0]["answer"] = "synthetic secret"
    elif change == "turn-label":
        corpus[0]["sessions"][0]["turns"][0]["has_answer"] = True
    else:
        corpus[0]["sessions"][0]["source_id"] = "answer-session"
    with pytest.raises(ValueError):
        projection.load_blind_projection(root, manifest_sha256=seal())


def test_reject_tampered_file_and_untrusted_manifest(bundle):
    root, _, _, _, seal = bundle
    digest = seal()
    with pytest.raises(ValueError):
        projection.load_blind_projection(root, manifest_sha256="0" * 64)
    (root / "queries.jsonl").write_text("{}\n", encoding="utf-8")
    with pytest.raises(ValueError):
        projection.load_blind_projection(root, manifest_sha256=digest)


def test_reject_extra_evaluator_file(bundle):
    root, _, _, _, seal = bundle
    digest = seal()
    (root / "gold.evaluator-only.jsonl").write_text("{}\n", encoding="utf-8")
    with pytest.raises(ValueError):
        projection.load_blind_projection(root, manifest_sha256=digest)


def test_reject_wrong_lineage(bundle):
    root, _, _, manifest, seal = bundle
    manifest["dataset_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        projection.load_blind_projection(root, manifest_sha256=seal())
