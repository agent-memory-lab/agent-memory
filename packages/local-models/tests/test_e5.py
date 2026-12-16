"""Exercise the offline deployment without external model files or an ONNX runtime."""

import asyncio
import sys
import threading
from hashlib import sha256
from types import SimpleNamespace

import pytest

from agent_memory_local_models import e5


def test_unapproved_artifacts_rejected_before_runtime_import(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "onnxruntime", None)
    (tmp_path / "tokenizer.json").write_bytes(b"invalid")
    (tmp_path / "model.onnx").write_bytes(b"invalid")
    with pytest.raises(ValueError, match="tokenizer.json"):
        e5.E5SmallV2(tmp_path)
    monkeypatch.setattr(e5, "TOKENIZER_SHA256", sha256(b"invalid").hexdigest())
    with pytest.raises(ValueError, match="model.onnx"):
        e5.E5SmallV2(tmp_path)


class Tokenizer:
    def encode(self, text, *, add_special_tokens):
        assert add_special_tokens
        return SimpleNamespace(ids=[101] + [1] * len(text.split()) + [102])


@pytest.fixture
def adapter():
    model = object.__new__(e5.E5SmallV2)
    model._tokenizer = Tokenizer()
    model._active = threading.Lock()
    return model


def test_exact_unpadded_counter_and_rejection_before_inference(adapter):
    assert adapter.count_tokens(["query: a", "passage: b c"]) == 9
    assert adapter.count_tokens(["passage: " + "x " * 509]) == 512
    for texts in (
        [], "query: text", ["query: text"] * 9, ["query: "], ["unknown: x"], [1],
        ["query: x", "passage: " + "x " * 510],
    ):
        with pytest.raises(ValueError):
            adapter.count_tokens(texts)
        with pytest.raises(ValueError):
            asyncio.run(adapter.embed(texts))


def test_order_masked_pooling_and_invalid_vectors(adapter):
    np = pytest.importorskip("numpy")
    hidden = np.zeros((2, 5, 384), dtype=np.float32)
    hidden[0, 0, 0] = 3
    hidden[0, 1, 1] = 4
    hidden[0, -1, :] = 999  # padding must never affect the result
    hidden[1, -1, 0] = -2

    def run(outputs, feed):
        assert outputs == ["last_hidden_state"]
        assert feed["input_ids"][0].tolist() == [101, 1, 1, 102, 0]
        assert feed["attention_mask"].tolist() == [[1, 1, 1, 1, 0], [1] * 5]
        assert not feed["token_type_ids"].any()
        return [hidden]

    adapter._session = SimpleNamespace(run=run)
    adapter._inputs = {"input_ids", "attention_mask", "token_type_ids"}
    adapter._pad = 0
    texts = ["query: a", "passage: b c"]
    first, second = asyncio.run(adapter.embed(texts))
    assert first == [0.6, 0.8] + [0.0] * 382
    assert second == [-1.0] + [0.0] * 383
    for value in (0, float("nan"), float("inf")):
        hidden[1, -1, 0] = value
        with pytest.raises(ValueError, match="invalid E5 embedding"):
            asyncio.run(adapter.embed(texts))
    hidden = hidden[:, :, :2]
    with pytest.raises(ValueError, match="shape"):
        asyncio.run(adapter.embed(texts))


def test_cancellation_holds_cpu_slot_until_worker_finishes(adapter):
    async def run():
        started, release = threading.Event(), threading.Event()

        def slow(_):
            started.set()
            assert release.wait(5)

        adapter._infer = slow
        task = asyncio.create_task(adapter.embed(["query: a"]))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            with pytest.raises(RuntimeError, match="still active"):
                await adapter.embed(["query: b"])
        finally:
            release.set()

    asyncio.run(run())
    assert not adapter._active.locked()


def test_rendered_counter_does_not_apply_embedding_truncation(adapter):
    assert adapter.count_rendered_tokens("word " * 600) == 602
    for invalid in ("", None, "x" * 65537):
        with pytest.raises(ValueError):
            adapter.count_rendered_tokens(invalid)
