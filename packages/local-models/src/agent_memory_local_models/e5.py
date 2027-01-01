"""Pinned E5 CPU embeddings for ModelRuntime.bind_semantic. No network access."""

import asyncio
import threading
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path

from agent_memory.retrieval.semantic import SemanticVectorSpec, VectorNormalization

MODEL_REVISION = "dca8b1a9dae0d4575df2bf423a5edb485a431236"
MODEL_SHA256 = "4b8205be2a3c5fc53c6534d76a2012064f7309c162b806f2889c6ec8ec4fdcba"
TOKENIZER_SHA256 = "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66"
SPEC = SemanticVectorSpec(
    "onnx-cpu", "intfloat/e5-small-v2", 384, VectorNormalization.L2,
    "masked-mean-l2-v1/" + sha256((MODEL_SHA256 + TOKENIZER_SHA256).encode()).hexdigest(),
)


MULTILINGUAL_REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
_MULTI_MODEL = "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665"
_MULTI_TOKENIZER = "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"
MULTILINGUAL_SPEC = SemanticVectorSpec(
    "onnx-cpu", "intfloat/multilingual-e5-small", 384, VectorNormalization.L2,
    "masked-mean-l2-v1/" + sha256((_MULTI_MODEL + _MULTI_TOKENIZER).encode()).hexdigest(),
)


def _read(path, limit, expected):
    # Load the same verified bytes into the runtime, even if the path changes.
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit or sha256(data).hexdigest() != expected:
        raise ValueError(f"unapproved E5 artifact: {path.name}")
    return data


class E5SmallV2:
    """One CPU inference at a time, up to eight already-prefixed texts."""

    dimensions = SPEC.dimension

    def __init__(self, model_dir):
        self._load(model_dir, TOKENIZER_SHA256, MODEL_SHA256, "[PAD]")

    def _load(self, model_dir, tokenizer_hash, model_hash, pad):
        root = Path(model_dir)
        tokenizer = _read(root / "tokenizer.json", 20_000_000, tokenizer_hash)
        model = _read(root / "model.onnx", 500_000_000, model_hash)
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self._tokenizer = Tokenizer.from_str(tokenizer.decode("utf-8"))
        self._tokenizer.no_truncation()
        self._tokenizer.no_padding()
        self._pad = self._tokenizer.token_to_id(pad)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            model, sess_options=options, providers=["CPUExecutionProvider"]
        )
        self._inputs = {x.name for x in self._session.get_inputs()}
        required = {"input_ids", "attention_mask"}
        if (
            self._pad is None
            or self._session.get_providers() != ["CPUExecutionProvider"]
            or not required <= self._inputs <= required | {"token_type_ids"}
            or "last_hidden_state" not in {x.name for x in self._session.get_outputs()}
        ):
            raise ValueError("unexpected E5 CPU deployment")
        self._active = threading.Lock()

    def _encode(self, texts):
        if (not isinstance(texts, Sequence) or isinstance(texts, (str, bytes))
                or not 1 <= len(texts) <= 8):
            raise ValueError("E5 requires a batch of 1..8 texts")
        rows = []
        for text in texts:
            if (type(text) is not str or len(text) > 65536
                    or not text.startswith(("query: ", "passage: "))
                    or not text.partition(": ")[2].strip()):
                raise ValueError("E5 requires bounded nonempty query: or passage: inputs")
            ids = self._tokenizer.encode(text, add_special_tokens=True).ids
            if not 1 <= len(ids) <= 512:
                raise ValueError("E5 input outside 1..512 tokens")
            rows.append(ids)
        return rows

    def count_tokens(self, texts: Sequence[str]) -> int:
        """Total unpadded model input, including prefixes and special tokens."""
        return sum(map(len, self._encode(texts)))

    def count_rendered_tokens(self, text: str) -> int:
        """Untruncated local WordPiece count, not an embedding or Reader request."""
        if type(text) is not str or not 1 <= len(text) <= 65536:
            raise ValueError("expected bounded rendered text")
        return len(self._tokenizer.encode(text, add_special_tokens=True).ids)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return await asyncio.to_thread(self._run, self._encode(texts))

    def _run(self, rows):
        # Cancellation of the awaiting coroutine cannot release a CPU worker.
        if not self._active.acquire(blocking=False):
            raise RuntimeError("E5 inference still active")
        try:
            return self._infer(rows)
        finally:
            self._active.release()

    def _infer(self, rows):
        import numpy as np

        ids = np.full((len(rows), max(map(len, rows))), self._pad, dtype=np.int64)
        mask = np.zeros_like(ids)
        for i, row in enumerate(rows):
            ids[i, :len(row)] = row
            mask[i, :len(row)] = 1
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self._inputs:
            feed["token_type_ids"] = np.zeros_like(ids)
        hidden, = self._session.run(["last_hidden_state"], feed)
        if hidden.shape != (*ids.shape, self.dimensions):
            raise ValueError("unexpected E5 output shape")
        pooled = np.where(mask[:, :, None], hidden, 0).sum(axis=1, dtype=np.float64)
        pooled /= mask.sum(axis=1, keepdims=True)
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        if not np.isfinite(norms).all() or (norms <= 0).any():
            raise ValueError("invalid E5 embedding")
        return (pooled / norms).tolist()


class MultilingualE5Small(E5SmallV2):
    """Separate multilingual vector space. Supply onnx/model.onnx as model.onnx."""

    def __init__(self, model_dir):
        self._load(model_dir, _MULTI_TOKENIZER, _MULTI_MODEL, "<pad>")
