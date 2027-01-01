"""Bounded, opt-in vectorized scans. No model, snapshot or answer cache."""
import asyncio
import heapq
import math
import struct
from collections import deque
from itertools import batched
from threading import Event


class ScanQueue:
    """One event loop and one immutable index configuration per queue.

    Freeze the batch before acquiring a read snapshot. Later requests never
    join a scan in progress, even if their query vectors are identical.
    """

    def __init__(self):
        self.pending = deque()
        self.worker = None

    async def submit(self, scan, capacity, query, limit):
        loop = asyncio.get_running_loop()
        if self.worker is not None and self.worker.get_loop() is not loop:
            raise RuntimeError("a scan queue cannot span active event loops")
        future = loop.create_future()
        self.pending.append((future, query, limit))
        if self.worker is None:
            self.worker = asyncio.create_task(self._drain(scan, capacity))
        return await future

    async def _drain(self, scan, capacity):
        try:
            while self.pending:
                batch = []
                while self.pending and len(batch) < capacity:
                    item = self.pending.popleft()
                    if not item[0].cancelled():
                        batch.append(item)
                if not batch:
                    continue
                await self._run(scan, batch)
        finally:
            self.worker = None
            while self.pending:
                self.pending.popleft()[0].cancel()

    @staticmethod
    async def _run(scan, batch):
        stop = Event()

        def cancelled(_):
            if all(f.cancelled() for f, _, _ in batch):
                stop.set()

        for future, _, _ in batch:
            future.add_done_callback(cancelled)
        try:
            requests = tuple((q, k) for _, q, k in batch)
            results = await asyncio.to_thread(scan, requests, stop)
            for (future, _, _), result in zip(batch, results, strict=True):
                if not future.done():
                    future.set_result(result)
        except asyncio.CancelledError:
            stop.set()
            for future, _, _ in batch:
                future.cancel()
            raise
        except Exception as error:
            for future, _, _ in batch:
                if not future.done():
                    future.set_exception(error)


def numpy_backend():
    try:
        import numpy
    except ImportError as error:
        raise RuntimeError("install the dense extra for vectorized SQLite search") from error
    return numpy


def top_k(rows, requests, dimension, stop):
    """Screen each bounded block, then rank survivors using the scalar oracle.

    Unit dot products have sum(abs(x*y)) <= 1. Allow for both the vector
    reduction and the cutoff's rounding error. Recheck all near ties including
    the entire block if necessary. The final ordering includes event ID.
    """
    np = numpy_backend()
    queries = np.asarray([q for q, _ in requests], dtype=np.float64)
    best = [[] for _ in requests]
    unpack = struct.Struct(f"<{dimension}d").unpack
    slack = 16 * dimension * math.ulp(1.0)
    block_size = max(1, min(1024, (2**20) // (8 * dimension)))
    for block in batched(rows, block_size):
        if stop.is_set():
            break
        if any(len(blob) != dimension * 8 for _, _, blob in block):
            raise ValueError("invalid stored vector size")
        matrix = np.frombuffer(b"".join(r[2] for r in block), dtype="<f8").reshape(-1, dimension)
        with np.errstate(over="ignore", invalid="ignore"):
            norms = np.sqrt(np.einsum("ij,ij->i", matrix, matrix))
        if not np.all(np.isfinite(norms)):
            raise ValueError("invalid stored unit vector")
        for j in np.flatnonzero(np.abs(norms - 1.0) > 1e-9 - slack):
            if not math.isclose(math.hypot(*unpack(block[j][2])), 1.0, abs_tol=1e-9):
                raise ValueError("invalid stored unit vector")
        scores = np.einsum("qd,nd->qn", queries, matrix)
        for i, (query, limit) in enumerate(requests):
            if stop.is_set():
                return best
            k = min(limit, len(block))
            cutoff = np.partition(scores[i], -k)[-k]
            for j in np.flatnonzero(scores[i] >= cutoff - slack):
                identity, revision, blob = block[j]
                best[i].append((-math.sumprod(query, unpack(blob)), identity, revision))
            best[i] = heapq.nsmallest(limit, best[i])
    return best
