"""Exercise the isolated CPU comparison with a synthetic 50-case projection."""
import asyncio
from collections import Counter
from hashlib import sha256
import json

import pytest

from experiments.public_longmemeval import v8_e5_development as runner
from experiments.public_longmemeval.tests.test_v8_dense_replay import pair


class FakeEncoder:
    def __init__(self, _):
        self.stats = Counter()
        self.manifest = dict(model_sha256=runner.e5.MODEL_SHA256,
                             tokenizer_sha256=runner.e5.TOKENIZER_SHA256,
                             revision=runner.e5.MODEL_REVISION, fake=True)

    async def embed_for_retrieval(self, query, documents):
        self.stats["inputs"] += len(documents) + 1
        return [(1.,) + (0.,) * 383] * (len(documents) + 1)


def test_missing_document_response_is_not_silently_ignored():
    class Short(FakeEncoder):
        async def embed_for_retrieval(self, query, documents):
            rows = await super().embed_for_retrieval(query, documents)
            return rows[:-1]

    with pytest.raises(ValueError):
        asyncio.run(runner.compare_case(Short(None), *pair("car")))


def test_full_pipeline_rejects_replaced_trace_and_never_exports_text(tmp_path, monkeypatch):
    prep, dense = runner.prep, runner.dense
    root = tmp_path / "workspace"
    root.mkdir()
    data, ids = [], []
    for i in range(50):
        qid = f"test-{i}" + ("_abs" if i >= 44 else "")
        ids.append("case-" + prep.public.stable(qid)[:24])
        data.append(dict(question_id=qid, question="CanaryQuestion blue?", question_type="multi-session",
            question_date="2025/01/03 00:00", answer_session_ids=["private-id"],
            haystack_session_ids=["private-id"], haystack_dates=["2025/01/02 00:00"],
            haystack_sessions=[[dict(role="user", content=f"CanaryMessage blue {j}.", has_answer=i < 44)
                                for j in range(2 if i < 35 else 1)]]))
    raw = json.dumps(data).encode()
    for module in (prep.public, prep.blind):
        monkeypatch.setattr(module, "DATASET_SHA256", sha256(raw).hexdigest())
    protocol = tmp_path / "synthetic"
    protocol.mkdir()
    prep.dev.write_new(protocol / prep.IDS, ids)
    digest = prep.public.sha(protocol / prep.IDS)
    monkeypatch.setattr(prep.blind, "DEVELOPMENT_IDS_SHA256", digest)
    prep.dev.write_new(protocol / "manifest.json", {"artifacts": {prep.IDS: digest}})
    for module in (prep, dense):
        monkeypatch.setattr(module, "PROTOCOL_DIR", protocol)
        monkeypatch.setattr(module, "MANIFEST_SHA256", prep.public.sha(protocol / "manifest.json"))
    monkeypatch.setattr(runner.e5, "E5CPU", FakeEncoder)
    source = root / prep.SOURCE
    source.write_bytes(raw)
    prep.project(root)
    assert not source.exists()
    source.write_bytes(raw)
    with pytest.raises(ValueError, match="blind"):
        asyncio.run(runner.freeze(root))
    source.unlink()
    asyncio.run(runner.freeze(root))
    frozen = (root / "trace.json")
    digest = prep.public.sha(frozen)
    source.write_bytes(raw)
    with pytest.raises(ValueError, match="digest"):
        runner.score(root, "0" * 64)
    assert source.exists() and not (root / "scoring.json").exists()
    runner.score(root, digest)
    exported = (root / "report.json").read_text(encoding="utf-8")
    result = json.loads(exported)
    assert not source.exists()
    assert result["stats"]["inputs"] == 100
    assert result["result"]["excluded"] == {"abstention": 6}
    assert result["result"]["metrics"]["bm25"]["turns"] == 79
    assert result["result"]["bm25_unlimited_delivery_differences"] == 0
    for arm in ("bm25_turn", "fusion_turn", "bm25_complete_turn", "fusion_complete_turn",
                "bm25_complete_turn_first", "fusion_complete_turn_first"):
        assert result["result"]["metrics"][arm]["turns"] == 79
        assert sum(result["result"]["metrics"][arm]["lost_turns"].values()) == 0
    for private in ("Canary", "private-id", "session-0000", "cluster-", ids[0]):
        assert private not in exported
