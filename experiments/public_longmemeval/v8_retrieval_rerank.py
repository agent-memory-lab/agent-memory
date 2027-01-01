"""R12-O: bounded zero-shot cross-encoder for the existing RRF candidate pool.

Experimental only. No download, labels, generation, or production authority.
Use the published BAAI artifact hashes, not a mutable model name. Both files
must be independently verified before loading; real ONNX compatibility and
retrieval/QA benefits remain separate acceptance gates.
"""
from collections import Counter
from hashlib import sha256
import math
from pathlib import Path

from agent_memory.retrieval.sqlite_event_windows import windows

MODEL_SHA256 = "15b9a8c3da82eddf263df571281166e00e9308fe19d077084b642ebfcaf06d2b"
TOKENIZER_SHA256 = "9eb652ac4e40cc093272bbbe0f55d521cf67570060227109b5cdc20945a4489e"
MAX_PAIR = 512
BATCH = 8
DEPTH = 64


def _read(path, limit, expected):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit or sha256(data).hexdigest() != expected:
        raise ValueError(f"unapproved cross-encoder artifact: {path.name}")
    return data


class BgeBaseCPU:
    """Local, content-pinned XLM-R cross-encoder; no implicit network access."""

    def __init__(self, model_dir):
        root = Path(model_dir)
        tokenizer = _read(root / "tokenizer.json", 20_000_000, TOKENIZER_SHA256)
        model = _read(root / "model.onnx", 1_200_000_000, MODEL_SHA256)
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_str(tokenizer.decode("utf-8"))
        self.tokenizer.no_truncation()
        self.tokenizer.no_padding()
        self.pad = self.tokenizer.token_to_id("<pad>")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            model, sess_options=options, providers=["CPUExecutionProvider"])
        self.inputs = {item.name for item in self.session.get_inputs()}
        required = {"input_ids", "attention_mask"}
        if (self.pad != 1
                or self.session.get_providers() != ["CPUExecutionProvider"]
                or not required <= self.inputs <= required | {"token_type_ids"}
                or "logits" not in {item.name for item in self.session.get_outputs()}):
            raise ValueError("unexpected BGE CPU deployment")

    def encode(self, question, text):
        # The tokenizer's pinned post-processor supplies pair special tokens.
        return tuple(self.tokenizer.encode(question, text, add_special_tokens=True).ids)

    def score(self, rows):
        import numpy as np

        if not 1 <= len(rows) <= BATCH or not all(1 <= len(r) <= MAX_PAIR for r in rows):
            raise ValueError("invalid cross-encoder batch")
        ids = np.full((len(rows), max(map(len, rows))), self.pad, dtype=np.int64)
        mask = np.zeros_like(ids)
        for i, row in enumerate(rows):
            ids[i, :len(row)] = row
            mask[i, :len(row)] = 1
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self.inputs:
            feed["token_type_ids"] = np.zeros_like(ids)
        logits, = self.session.run(["logits"], feed)
        if logits.shape not in ((len(rows),), (len(rows), 1)):
            raise ValueError("unexpected BGE logit shape")
        return logits.reshape(-1).tolist()


class CrossEncoderRanker:
    """Exact permutation of caller's RRF pool, with hard cumulative allowances.

    Long occurrences use overlapping native windows, split further when the
    pair exceeds the actual tokenizer limit. Maximum logit per occurrence is
    an explicit zero-shot baseline (not evidence support or temporal reasoning).
    Reserve the whole case before scoring; failed inference consumes attempted
    allowance and is never retried. Charge both unpadded and padded tokens.
    """

    def __init__(self, encoder, *, max_calls, max_input):
        if (type(max_calls) is not int or max_calls < 1
                or type(max_input) is not int or max_input < 1):
            raise ValueError("invalid cross-encoder allowance")
        self.encoder = encoder
        self.max_calls, self.max_input = max_calls, max_input
        self.usage = Counter()

    @classmethod
    def pinned(cls, model_dir, **allowance):
        return cls(BgeBaseCPU(model_dir), **allowance)

    def _windows(self, question, text):
        if not text.strip():
            return
        ids = tuple(self.encoder.encode(question, text))
        if not ids or any(type(i) is not int or i < 0 for i in ids):
            raise ValueError("invalid cross-encoder token IDs")
        if len(ids) <= MAX_PAIR:
            yield ids
            return
        if len(text) <= 1:
            raise ValueError("question and minimal passage exceed pair budget")
        mid = len(text) // 2
        overlap = min(16, (len(text) - 2) // 4)
        yield from self._windows(question, text[:mid + overlap])
        yield from self._windows(question, text[mid - overlap:])

    def __call__(self, question, rows):
        rows = tuple(rows)
        if (type(question) is not str or not question.strip()
                or len(rows) > DEPTH
                or any(type(r.source_id) is not str or not r.source_id
                       or type(r.text) is not str or not r.text.strip() for r in rows)):
            raise ValueError("invalid cross-encoder case")
        if len({r.source_id for r in rows}) != len(rows):
            raise ValueError("duplicate cross-encoder source identity")
        if not rows:
            return ()

        batches, pending = [], []
        padded, calls = 0, 0

        def reserve_batch():
            nonlocal padded, calls
            keys, ids = zip(*pending, strict=True)
            unpadded = sum(map(len, ids))
            cost = len(ids) * max(map(len, ids))
            calls += 1
            padded += cost
            if (self.usage["attempted_calls"] + calls > self.max_calls
                    or self.usage["attempted_padded_input"] + padded > self.max_input):
                raise ValueError("cross-encoder case exceeds remaining allowance")
            batches.append((keys, ids, unpadded, cost))
            pending.clear()

        for row in rows:
            found = False
            for window in windows(row.text):
                for ids in self._windows(question, window):
                    found = True
                    pending.append((row.source_id, ids))
                    if len(pending) == BATCH:
                        reserve_batch()
            if not found:
                raise ValueError("empty cross-encoder occurrence")
        if pending:
            reserve_batch()

        scores = {}
        for keys, ids, unpadded, cost in batches:
            self.usage.update(attempted_calls=1, attempted_input=unpadded,
                              attempted_padded_input=cost)
            values = tuple(self.encoder.score(ids))
            if (len(values) != len(keys)
                    or any(type(x) not in (int, float) or not math.isfinite(x) for x in values)):
                raise ValueError("invalid cross-encoder score batch")
            self.usage.update(calls=1, input=unpadded, padded_input=cost, windows=len(keys))
            for key, value in zip(keys, values, strict=True):
                scores[key] = max(value, scores.get(key, -math.inf))
        if len(scores) != len(rows):
            raise ValueError("cross-encoder source coverage mismatch")
        self.usage.update(completed_cases=1, source_rows=len(rows))
        # Stable ties preserve the existing RRF order; no arbitrary source bias.
        return tuple(sorted((r.source_id for r in rows), key=lambda k: -scores[k]))
