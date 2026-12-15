"""Opt-in exact cosine baseline for ordinary, explicitly supplied SQLite events.

Only the trusted writer supplies the texts it is authorized to embed. No source
enumeration, model calls under a transaction, implicit provider or remote retry.
A scoped index is a candidate source, never a completeness or access proof.
"""

import asyncio
import heapq
import math
import struct
from collections.abc import Mapping
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from hashlib import sha256
from threading import Event
from uuid import uuid4

from ..domain import MemoryChannel, MemoryItem, MemoryKind, MemoryScope, canonical_json
from ..operations.sqlite_restore_state import require_generation
from . import semantic_scan
from . import sqlite_lexical_index as spans
from .semantic import (
    ScopedSemanticMatch, SemanticIndexDescriptor, SemanticIndexState, SemanticVectorSpec,
    _validated_vector,
)
from .vector_math import normalize_l2


class StaleSemanticSource(ValueError):
    """The event or the indexing reservation is no longer eligible."""


_DDL = (
    """CREATE TABLE IF NOT EXISTS semantic_event_vectors_v1(
        partition_key TEXT NOT NULL, generation TEXT NOT NULL,
        event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
        revision TEXT NOT NULL, reservation TEXT, embedding BLOB,
        PRIMARY KEY(partition_key, generation, event_id)
    ) WITHOUT ROWID""",
    """CREATE INDEX IF NOT EXISTS semantic_event_invalidation_v1
       ON semantic_event_vectors_v1(event_id)""",
    # Delete triggers cover maintenance connections with foreign keys disabled.
    *[f"""CREATE TRIGGER IF NOT EXISTS semantic_event_{op}_v1 AFTER {op} ON events
          BEGIN DELETE FROM semantic_event_vectors_v1 WHERE event_id=OLD.id; END"""
      for op in ("UPDATE", "DELETE")],
)

# Exact partition, live native source and the same original revision used by
# delivery. A span locator is independent of lexical terms and BM25 top-k.
_SOURCE = """
    FROM events e JOIN lexical_chunks c ON c.source_table='events'
      AND c.source_id=e.id AND c.partition_key=e.partition_key AND c.span_start=0
      AND c.span_end=c.source_chars
    WHERE e.partition_key=? AND e.id=? AND e.archived_at IS NULL
      AND e.event_type='agent.memory'
      AND NOT EXISTS (SELECT 1 FROM retention_entries t WHERE t.partition_key=e.partition_key
                      AND t.kind='ticket' AND t.event_id=e.id)
"""


@dataclass(frozen=True, slots=True)
class SQLiteSemanticIndex:
    repository: object
    scope: MemoryScope
    spec: SemanticVectorSpec
    index_version: str
    restore_generation: str | None = None
    vector_batch_size: int | None = None
    _queue: semantic_scan.ScanQueue = field(
        default_factory=semantic_scan.ScanQueue, init=False, repr=False, compare=False
    )
    _scan: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False, compare=False)

    def __post_init__(self):
        if not isinstance(self.scope, MemoryScope):
            raise TypeError("a fixed memory scope is required")
        SemanticIndexDescriptor(self.spec, self.index_version, SemanticIndexState.READY)
        if self.vector_batch_size is not None:
            if type(self.vector_batch_size) is not int or not 1 <= self.vector_batch_size <= 32:
                raise ValueError("expected vector_batch_size in 1..32")
            semantic_scan.numpy_backend()

    @property
    def _key(self):
        identity = canonical_json([asdict(self.spec), self.index_version])
        return self.scope.partition_key(), sha256(identity.encode()).hexdigest()

    @contextmanager
    def _transaction(self, *, write=False, check=True):
        with closing(self.repository._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            require_generation(db, self.restore_generation)
            if check and not self._installed(db):
                raise RuntimeError("semantic index is unavailable")
            yield db

    async def initialize(self):
        """Install the cache only after initializing the owning repository."""
        await asyncio.to_thread(self._install)

    def _install(self):
        with self._transaction(write=True, check=False) as db:
            for statement in _DDL:
                db.execute(statement)

    async def describe(self):
        return await asyncio.to_thread(self._describe)

    @staticmethod
    def _installed(db):
        return db.execute(
            "SELECT count(*) FROM sqlite_master WHERE "
            "(type='table' AND name='semantic_event_vectors_v1') OR "
            "(type='trigger' AND tbl_name='events' AND name IN "
            "('semantic_event_UPDATE_v1','semantic_event_DELETE_v1'))"
        ).fetchone()[0] == 3

    def _describe(self):
        with self._transaction(check=False) as db:
            ready = self._installed(db)
        state = SemanticIndexState.READY if ready else SemanticIndexState.UNAVAILABLE
        return SemanticIndexDescriptor(self.spec, self.index_version, state)

    def _unit(self, values):
        vector = _validated_vector(values, self.spec)
        if not any(vector):
            raise ValueError("cosine requires a nonzero vector")
        return normalize_l2(vector)

    def _source(self, db, identity, protected):
        if identity in protected:
            return None
        return db.execute(
            "SELECT e.content, e.occurred_at, e.event_type, c.*" + _SOURCE,
            (self.scope.partition_key(), identity),
        ).fetchone()

    async def index_events(self, events: Mapping[str, str], encoder) -> int:
        """Encode one bounded {event_id: original_text} batch outside SQLite.

        encoder.vector_spec() must match; encoder.embed(texts) preserves order.
        Configure a locally trusted or separately authorized document encoder.
        A newer reservation or removal defeats an older in-flight batch.
        """
        if not isinstance(events, Mapping) or not 1 <= len(events) <= 128:
            raise ValueError("expected a bounded mapping of 1..128 events")
        if encoder.vector_spec() != self.spec:
            raise ValueError("expected 1..128 events and a compatible encoder")
        batch = tuple(events.items())
        if any(type(k) is not str or not k or type(t) is not str
               or not 1 <= len(t) <= spans.CHUNK_CHARS for k, t in batch):
            raise ValueError("expected complete single-span event texts")
        revisions = tuple((k, sha256(t.encode()).hexdigest()) for k, t in batch)
        token = uuid4().hex
        await asyncio.to_thread(self._write, revisions, token, None)
        try:
            vectors = tuple(await encoder.embed(tuple(t for _, t in batch)))
            if len(vectors) != len(batch) or encoder.vector_spec() != self.spec:
                raise ValueError("embedding batch or specification changed")
            blobs = tuple(struct.pack(f"<{self.spec.dimension}d", *self._unit(v)) for v in vectors)
            await asyncio.to_thread(self._write, revisions, token, blobs)
        except BaseException:
            await asyncio.to_thread(self._release, token)
            raise
        return len(batch)

    def _write(self, revisions, token, blobs):
        with self._transaction(write=True) as db:
            protected = set(self.repository._admission_protected_sources(db, self.scope))
            for i, (identity, revision) in enumerate(revisions):
                row = self._source(db, identity, protected)
                if (row is None or row["source_revision"] != revision
                        or sha256(row["content"].encode()).hexdigest() != revision):
                    raise StaleSemanticSource("source unavailable or changed")
                if blobs is None:
                    db.execute(
                        """INSERT INTO semantic_event_vectors_v1
                           VALUES(?,?,?,?,?,NULL)
                           ON CONFLICT(partition_key,generation,event_id)
                           DO UPDATE SET reservation=excluded.reservation,
                           embedding=CASE WHEN revision=excluded.revision THEN embedding END,
                           revision=excluded.revision""",
                        (*self._key, identity, revision, token),
                    )
                elif db.execute(
                    """UPDATE semantic_event_vectors_v1 SET embedding=?,reservation=NULL
                       WHERE partition_key=? AND generation=? AND event_id=?
                         AND revision=? AND reservation=?""",
                    (blobs[i], *self._key, identity, revision, token),
                ).rowcount != 1:
                    raise StaleSemanticSource("index reservation superseded")

    def _release(self, token):
        with self._transaction(write=True) as db:
            where = " WHERE partition_key=? AND generation=? AND reservation=?"
            args = (*self._key, token)
            db.execute("DELETE FROM semantic_event_vectors_v1" + where +
                       " AND embedding IS NULL", args)
            db.execute("UPDATE semantic_event_vectors_v1 SET reservation=NULL" + where, args)

    async def invalidate(self, event_ids):
        """Evict selected events in this generation without erasing originals."""
        if (not isinstance(event_ids, (tuple, list)) or not 1 <= len(event_ids) <= 128
                or any(type(key) is not str or not key for key in event_ids)):
            raise ValueError("expected 1..128 event IDs")
        await asyncio.to_thread(self._invalidate, tuple(event_ids))

    def _invalidate(self, event_ids):
        with self._transaction(write=True) as db:
            db.executemany(
                "DELETE FROM semantic_event_vectors_v1 WHERE partition_key=? "
                "AND generation=? AND event_id=?", ((*self._key, key) for key in event_ids),
            )

    async def clear(self):
        """Invalidate this generation, including pending publications."""
        await asyncio.to_thread(self._clear)

    def _clear(self):
        with self._transaction(write=True) as db:
            db.execute("DELETE FROM semantic_event_vectors_v1 WHERE partition_key=? "
                       "AND generation=?", self._key)

    async def search(self, vector, scope, *, limit):
        if scope != self.scope:
            raise ValueError("semantic search outside bound scope")
        if type(limit) is not int or not 1 <= limit <= 256:
            raise ValueError("expected limit in 1..256")
        query = self._unit(vector)
        if self.vector_batch_size is not None:
            return await self._queue.submit(self._search_batch, self.vector_batch_size, query, limit)
        # Concurrent Python row scans compete for the GIL on every SQLite step.
        # Queue before allocating workers. Each caller still gets its own snapshot.
        async with self._scan:
            stop = Event()
            try:
                return await asyncio.to_thread(self._search, query, limit, stop)
            finally:
                # Cancelled plugins must not pin a WAL snapshot for the full scan.
                stop.set()

    def _search(self, query, limit, stop):
        return self._search_batch(((query, limit),), stop)[0]

    def _search_batch(self, requests, stop):
        with self._transaction() as db:
            db.set_progress_handler(stop.is_set, 1000)
            protected = set(self.repository._admission_protected_sources(db, self.scope))
            rows = db.execute(
                """SELECT v.event_id, v.revision, v.embedding FROM semantic_event_vectors_v1 v
                   JOIN events e ON e.id=v.event_id AND e.partition_key=v.partition_key
                   WHERE v.partition_key=? AND v.generation=? AND v.embedding IS NOT NULL
                     AND e.archived_at IS NULL""", self._key,
            )

            if self.vector_batch_size is not None:
                visible = (row for row in rows if row[0] not in protected)
                ranked = semantic_scan.top_k(visible, requests, self.spec.dimension, stop)
                return tuple(self._hydrate(db, top, protected) for top in ranked)

            (query, limit), = requests

            def scores():
                for identity, revision, blob in rows:
                    if stop.is_set():
                        return
                    if identity in protected:
                        continue
                    values = struct.unpack(f"<{self.spec.dimension}d", blob)
                    if not math.isclose(math.hypot(*values), 1.0, abs_tol=1e-9):
                        raise ValueError("invalid stored unit vector")
                    yield -math.sumprod(query, values), identity, revision

            return (self._hydrate(db, heapq.nsmallest(limit, scores()), protected),)

    def _hydrate(self, db, ranked, protected):
        matches = []
        for negative, identity, revision in ranked:
            row = self._source(db, identity, protected)
            if (row is None or row["source_revision"] != revision
                    or sha256(row["content"].encode()).hexdigest() != revision):
                continue
            score = min(1.0, max(-1.0, -negative))
            item = MemoryItem(
                identity, MemoryKind.EVENT, row["content"], score,
                datetime.fromisoformat(row["occurred_at"]),
                {"event_type": row["event_type"], "source_event_ids": (identity,),
                 **spans.lineage(row)},
            )
            matches.append(ScopedSemanticMatch(
                self.scope, item, MemoryChannel.EPISODIC, (identity,), score, self.index_version,
            ))
        return tuple(matches)
