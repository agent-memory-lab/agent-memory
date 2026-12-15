"""Offline exact-search check. No model, paid traffic or benchmark labels.

PYTHONPATH=src python3.13 examples/v8_sqlite_semantic.py
"""
import argparse
import asyncio
import math
import random
import statistics
from dataclasses import replace
import tempfile
import time
from pathlib import Path

from agent_memory.domain import MemoryEvent, MemoryScope
from agent_memory.retrieval.semantic import SemanticVectorSpec, VectorNormalization
from agent_memory.retrieval.sqlite_semantic import SQLiteSemanticIndex
from agent_memory.sqlite import SQLiteMemoryRepository


class SyntheticEncoder:
    """Repeatable mechanical test only. These vectors have no semantic meaning."""

    def vector_spec(self):
        return SemanticVectorSpec("local", "random", 384, VectorNormalization.L2, "v1")

    async def embed(self, texts):
        return [random.Random(text).choices((-1.0, 1.0), k=384) for text in texts]


async def compare(index, rows, encoder):
    # For equal-magnitude signed coordinates the exact ranking is Hamming distance.
    def bits(vector):
        return sum(1 << i for i, x in enumerate(vector) if x > 0)

    corpus = {key: bits(random.Random(t).choices((-1, 1), k=384)) for key, t in rows.items()}
    queries = await encoder.embed([f"held out {i}" for i in range(64)])
    expected = []
    for query in queries:
        mask = bits(query)
        expected.append(sorted(rows, key=lambda k: ((mask ^ corpus[k]).bit_count(), k))[:8])

    async def check(engine, i):
        start = time.perf_counter()
        result = await engine.search(queries[i], engine.scope, limit=8)
        elapsed = 1000 * (time.perf_counter() - start)
        if [r.item.id for r in result] != expected[i]:
            raise AssertionError(f"top-8 mismatch for query {i}")
        return elapsed

    for size in (None, 32):
        engine = replace(index, vector_batch_size=size)
        await check(engine, 0)
        for parallel in (1, 8, 32):
            samples = []
            for start in range(0, len(queries), parallel):
                samples.extend(await asyncio.gather(
                    *(check(engine, j) for j in range(start, start + parallel))
                ))
            print(len(rows), size or "scalar", parallel, round(statistics.median(samples), 2),
                  round(sorted(samples)[60], 2), sum(x > 2000 for x in samples), flush=True)


async def run(db, *, concurrent=False, compare_scans=False):
    repo = SQLiteMemoryRepository(db)
    scope = MemoryScope("private", session_id="test")
    encoder = SyntheticEncoder()
    index = SQLiteSemanticIndex(repo, scope, encoder.vector_spec(), "g1")
    await repo.initialize()
    await index.initialize()
    rows = {}
    for count in (1000, 10000):
        for start in range(len(rows), count, 128):
            batch = {str(i): f"document {i}" for i in range(start, min(start + 128, count))}
            async with repo.unit_of_work() as uow:
                for identity, text in batch.items():
                    await uow.append_event(MemoryEvent(scope, "agent.memory", text, id=identity))
            await index.index_events(batch, encoder)
            rows.update(batch)
        if compare_scans:
            await compare(replace(index, repository=SQLiteMemoryRepository(db)), rows, encoder)
            continue
        query, = await encoder.embed(("unseen query",))
        # Independent ordering oracle over raw, equal-norm vectors.
        expected = sorted(rows, key=lambda key: (
            -sum(a*b for a, b in zip(query, random.Random(rows[key]).choices((-1, 1), k=384))),
            key,
        ))[:8]
        reopened = SQLiteSemanticIndex(SQLiteMemoryRepository(db), scope, index.spec, "g1")
        async def search():
            start = time.perf_counter()
            result = await reopened.search(query, scope, limit=8)
            elapsed = 1000 * (time.perf_counter() - start)
            assert [r.item.id for r in result] == expected
            return elapsed

        await search()
        for parallel in ((1, 8, 32) if concurrent else (1,)):
            timings = []
            trials = 64 if concurrent else 32
            for _ in range(trials // parallel):
                timings.extend(await asyncio.gather(*(search() for _ in range(parallel))))
            p95 = sorted(timings)[math.ceil(0.95 * len(timings)) - 1]
            slow = sum(t > 2000 for t in timings)
            print(f"{count} events / 384 dimensions / top 8 exact / concurrency {parallel} / "
                  f"P50 {statistics.median(timings):.2f} ms / P95 {p95:.2f} ms / "
                  f"above 2s {slow}/{trials}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--concurrent", action="store_true")
    options.add_argument("--compare", action="store_true",
                         help="64 distinct queries, scalar then dense extra, 1/8/32 concurrency")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as root:
        if args.compare:
            print("events batch concurrency p50_ms p95_ms above_2s")
        asyncio.run(run(Path(root) / "memory.db", concurrent=args.concurrent,
                        compare_scans=args.compare))
