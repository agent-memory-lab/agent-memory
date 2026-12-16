"""Exact ranking, snapshot and cancellation contracts of the optional dense extra."""
import asyncio
import math
import random
import struct
import sys
from dataclasses import replace
from threading import Event

import pytest
from test_v8_sqlite_semantic import Encoder, OTHER, SCOPE, TEXT, setup

from agent_memory.retrieval import semantic_scan
from agent_memory.retrieval.sqlite_semantic import SQLiteSemanticIndex
from agent_memory.retrieval.vector_math import normalize_l2


@pytest.mark.parametrize("dimension", [2, 31, 384, 4097])
def test_distinct_queries_ties_and_block_boundaries_match_scalar(dimension):
    rng = random.Random(139)
    queries = [normalize_l2([rng.uniform(-1, 1) for _ in range(dimension)])
               for _ in range(4)]
    requests = tuple(zip(queries, [1, 5, 8, 256]))
    rows, oracle = [], [[] for _ in requests]
    for i in range(1033 if dimension < 4096 else 91):
        if i % 3:
            vec = normalize_l2([rng.uniform(-1, 1) for _ in range(dimension)])
        else:
            # Many identical maxima and near ties, in reverse tie-break order.
            vec = normalize_l2([queries[0][0] + (i % 5) * 1e-15, *queries[0][1:]])
        key = f"doc-{2000-i}"
        rows.append((key, "rev", struct.pack(f"<{dimension}d", *vec)))
        for dest, (query, _) in zip(oracle, requests):
            dest.append((-math.sumprod(query, vec), key, "rev"))
    actual = semantic_scan.top_k(iter(rows), requests, dimension, Event())
    assert actual == [sorted(values)[:k] for values, (_, k) in zip(oracle, requests)]


def test_batch_members_get_independent_evidence_and_limits(tmp_path, monkeypatch):
    async def run():
        raw, docs = await setup(tmp_path / "batch.db")
        await raw.index_events(docs, Encoder())
        index = replace(raw, vector_batch_size=3)
        calls = []
        original = SQLiteSemanticIndex._search_batch

        def scan(self, requests, stop):
            calls.append(len(requests))
            return original(self, requests, stop)

        monkeypatch.setattr(SQLiteSemanticIndex, "_search_batch", scan)
        args = [((1, 0), 1), ((0, 1), 2), ((1, 0), 1), ((-1, 0), 1)]
        result = await asyncio.gather(*(index.search(q, SCOPE, limit=k) for q, k in args))
        assert calls == [3, 1]
        assert [r[0].item.text for r in result] == [TEXT, OTHER, TEXT, OTHER]
        assert list(map(len, result)) == [1, 2, 1, 1]
        assert result[0] == result[2]
        assert result[0][0].item.metadata is not result[2][0].item.metadata
        with pytest.raises(ValueError, match="scope"):
            await index.search((1, 0), replace(SCOPE, session_id="foreign"), limit=2)
        assert calls == [3, 1]

    asyncio.run(run())


def test_cancellation_and_new_arrivals_do_not_share_old_snapshot(tmp_path, monkeypatch):
    async def run():
        raw, docs = await setup(tmp_path / "arrival.db")
        await raw.index_events(docs, Encoder())
        index = replace(raw, vector_batch_size=8)
        original = SQLiteSemanticIndex._search_batch
        entered, resume = Event(), Event()
        calls = []

        def scan(self, requests, stop):
            result = original(self, requests, stop)
            calls.append(len(requests))
            if len(calls) == 1:
                entered.set()
                assert resume.wait(10)
                assert not stop.is_set()
            return result

        monkeypatch.setattr(SQLiteSemanticIndex, "_search_batch", scan)

        def request():
            return asyncio.create_task(index.search((1, 0), SCOPE, limit=1))

        first, sibling = request(), request()
        assert await asyncio.to_thread(entered.wait, 5)
        try:
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            await index.invalidate([next(iter(docs))])
            late, abandoned = request(), request()
            await asyncio.sleep(0)
            abandoned.cancel()
            with pytest.raises(asyncio.CancelledError):
                await abandoned
        finally:
            resume.set()
        assert (await sibling)[0].item.text == TEXT
        assert (await late)[0].item.text == OTHER
        assert calls == [2, 1]

    asyncio.run(run())


def test_failed_batch_can_recover_and_cancelled_batch_stops(tmp_path, monkeypatch):
    async def run():
        raw, docs = await setup(tmp_path / "errors.db")
        index = replace(raw, vector_batch_size=8)
        await index.index_events(docs, Encoder())
        with raw.repository._connection() as db:
            db.execute("UPDATE semantic_event_vectors_v1 SET embedding=zeroblob(16)")
        failures = await asyncio.gather(
            *(index.search((1, 0), SCOPE, limit=1) for _ in range(2)), return_exceptions=True
        )
        assert all(isinstance(error, ValueError) for error in failures)
        await index.index_events(docs, Encoder())
        assert (await index.search((1, 0), SCOPE, limit=1))[0].item.text == TEXT
        entered, stopped = Event(), Event()

        def scan(self, requests, stop):
            entered.set()
            if stop.wait(5):
                stopped.set()
            return [()] * len(requests)

        monkeypatch.setattr(SQLiteSemanticIndex, "_search_batch", scan)
        job = asyncio.create_task(index.search((1, 0), SCOPE, limit=1))
        assert await asyncio.to_thread(entered.wait, 5)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert await asyncio.to_thread(stopped.wait, 5)

    asyncio.run(run())


def test_missing_extra_is_explicit_and_scalar_still_works(tmp_path, monkeypatch):
    async def run():
        raw, docs = await setup(tmp_path / "plain.db")
        monkeypatch.setitem(sys.modules, "numpy", None)
        with pytest.raises(RuntimeError, match="dense extra"):
            replace(raw, vector_batch_size=8)
        for invalid in (True, 0, 33, 4.5):
            with pytest.raises(ValueError, match="vector_batch_size"):
                replace(raw, vector_batch_size=invalid)
        await raw.index_events(docs, Encoder())
        assert (await raw.search((1, 0), SCOPE, limit=1))[0].item.text == TEXT

    asyncio.run(run())
