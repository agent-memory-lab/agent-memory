"""R12-K opt-in E5 whole-occurrence ranker for isolated blind evaluation.

Reuse the native character windows and pinned E5 CPU model. Every nonblank
window is encoded; never truncate, silently omit a source, or feed gold.
No persistent index/cache and no production authority claim.
"""
import asyncio
from collections import Counter
import math

from agent_memory.retrieval.sqlite_event_windows import windows


class E5Ranker:
    """One synchronous experiment adapter; the model has an async embed API.

    Caps apply across all cases for this adapter. Before each case, count all
    inputs and reserve the complete case's physical allowance. Failed calls
    consume attempted allowance and propagate; no implicit retry. Report
    build/query tokens separately (the model has no generated output).
    """

    def __init__(self, encoder, *, max_calls, max_input):
        if (type(max_calls) is not int or max_calls < 1
                or type(max_input) is not int or max_input < 1
                or type(encoder.dimensions) is not int or encoder.dimensions < 1):
            raise ValueError("invalid E5 experiment allowance")
        self.encoder = encoder
        self.max_calls, self.max_input = max_calls, max_input
        self.usage = Counter()

    @classmethod
    def pinned(cls, model_dir, **allowance):
        from agent_memory_local_models.e5 import E5SmallV2

        return cls(E5SmallV2(model_dir), **allowance)

    def _count(self, texts):
        n = self.encoder.count_tokens(texts)
        if type(n) is not int or not len(texts) <= n <= 512 * len(texts):
            raise ValueError("invalid E5 input count")
        return n

    def _passages(self, text):
        # Native windows can exceed 512 E5 tokens on dense text. Split such
        # windows further with overlap; all nonblank source characters remain
        # covered. Failure on a minimal span is explicit, never a partial rank.
        if not text.strip():
            return
        passage = "passage: " + text
        try:
            self._count([passage])
        except ValueError:
            if len(text) <= 1:
                raise
            mid = len(text) // 2
            overlap = min(16, (len(text) - 2) // 4)
            yield from self._passages(text[:mid + overlap])
            yield from self._passages(text[mid - overlap:])
        else:
            yield passage

    def _vector(self, vector):
        values = tuple(vector)
        if (len(values) != self.encoder.dimensions
                or any(type(x) not in (int, float) or not math.isfinite(x) for x in values)
                or not math.isclose(math.hypot(*values), 1.0, rel_tol=0, abs_tol=1e-6)):
            raise ValueError("invalid E5 unit vector")
        return values

    async def _invoke(self, texts, n, kind):
        self.usage["attempted_calls"] += 1
        self.usage["attempted_input"] += n
        self.usage[kind + "_attempted_calls"] += 1
        self.usage[kind + "_attempted_input"] += n
        vectors = await self.encoder.embed(texts)
        if len(vectors) != len(texts):
            raise ValueError("E5 batch cardinality mismatch")
        vectors = tuple(self._vector(v) for v in vectors)
        self.usage[kind + "_calls"] += 1
        self.usage[kind + "_input"] += n
        return vectors

    def __call__(self, question, rows, depth):
        if type(question) is not str or not question.strip() or type(depth) is not int or not 1 <= depth <= 64:
            raise ValueError("invalid E5 query or depth")
        if not rows:
            return ()
        if len({r.source_id for r in rows}) != len(rows):
            raise ValueError("duplicate E5 source identity")
        query = ["query: " + question]
        qn = self._count(query)
        batches, pending = [], []
        total, calls = qn, 1

        def append_batch():
            nonlocal total, calls
            ids, texts = zip(*pending, strict=True)
            n = self._count(texts)
            total += n
            calls += 1
            if (self.usage["attempted_calls"] + calls > self.max_calls
                    or self.usage["attempted_input"] + total > self.max_input):
                raise ValueError("E5 case exceeds remaining allowance")
            batches.append((ids, texts, n))
            pending.clear()

        for row in rows:
            emitted = False
            for window in windows(row.text):
                for passage in self._passages(window):
                    emitted = True
                    pending.append((row.source_id, passage))
                    if len(pending) == 8:
                        append_batch()
            if not emitted:
                raise ValueError("empty E5 occurrence")
        if pending:
            append_batch()

        async def rank():
            q, = await self._invoke(query, qn, "query")
            scores = {}
            for ids, texts, n in batches:
                vectors = await self._invoke(texts, n, "build")
                for key, vector in zip(ids, vectors, strict=True):
                    score = math.fsum(x * y for x, y in zip(q, vector, strict=True))
                    scores[key] = max(score, scores.get(key, -math.inf))
            if len(scores) != len(rows):
                raise ValueError("E5 source coverage mismatch")
            self.usage["completed_cases"] += 1
            self.usage["source_rows"] += len(rows)
            self.usage["windows"] += sum(len(ids) for ids, _, _ in batches)
            return tuple(sorted(scores, key=lambda key: (-scores[key], key))[:depth])

        return asyncio.run(rank())
