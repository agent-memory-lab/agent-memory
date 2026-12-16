"""Use the same exact, bounded event for independent lexical and dense hits."""

import json
from dataclasses import replace
from hashlib import sha256

from . import sqlite_lexical_index as spans
from .evidence import MAX_SOURCE_WINDOW_CHARS, SourceEvidence

STRIDE = spans.CHUNK_CHARS - spans.CHUNK_OVERLAP
MAX_WINDOWS = 1 + (MAX_SOURCE_WINDOW_CHARS - spans.CHUNK_CHARS + STRIDE - 1) // STRIDE
FORMAT = ("whole-event-max/1", spans.CHUNK_CHARS, STRIDE, MAX_SOURCE_WINDOW_CHARS)


def windows(text):
    for start in range(0, len(text), STRIDE):
        yield text[start:start + spans.CHUNK_CHARS]
        if start + spans.CHUNK_CHARS >= len(text):
            break


def pack(groups, vectors):
    """One atomic reservation per event, one count byte and 1..5 unit vectors."""
    iterator = iter(vectors)
    return tuple(bytes([len(group)]) + b"".join(next(iterator) for _ in group)
                 for group in groups)


def expand_rows(rows, dimension):
    size = 8 * dimension
    for identity, revision, blob, chars in rows:
        expected = 1 + max(0, chars - spans.CHUNK_CHARS + STRIDE - 1) // STRIDE
        if (not isinstance(blob, bytes) or not blob or not 1 <= blob[0] == expected <= MAX_WINDOWS
                or len(blob) != 1 + blob[0] * size):
            raise ValueError("invalid stored window vectors")
        for i in range(1, len(blob), size):
            yield identity, revision, blob[i:i + size]


def distinct(ranked, limit):
    # The first K * MAX_WINDOWS hits must contain the best K distinct events
    # (or all events). Both scalar and vectorized scans use the same tie order.
    seen = set()
    for hit in ranked:
        if hit[1] not in seen:
            seen.add(hit[1])
            yield hit
            if len(seen) == limit:
                return


def read_event(db, scope, identity, protected, *, whole):
    if identity in protected:
        return None
    row = db.execute(
        """SELECT e.content, e.occurred_at, e.event_type, c.*
           FROM events e JOIN lexical_chunks c ON c.source_table='events'
             AND c.source_id=e.id AND c.partition_key=e.partition_key AND c.span_start=0
           WHERE e.partition_key=? AND e.id=? AND e.archived_at IS NULL
             AND e.event_type='agent.memory' AND c.source_chars<=? AND length(CAST(e.content AS BLOB))<=4*c.source_chars
             AND NOT EXISTS (SELECT 1 FROM retention_entries t WHERE t.partition_key=e.partition_key
                             AND t.kind='ticket' AND t.event_id=e.id)""",
        (scope.partition_key(), identity, MAX_SOURCE_WINDOW_CHARS if whole else spans.CHUNK_CHARS),
    ).fetchone()
    if row is None or len(row["content"]) != row["source_chars"]:
        return None
    if row["span_end"] == row["source_chars"]:
        return row
    if not whole:
        return None
    key = ["events", identity, row["source_revision"], 0, row["source_chars"]]
    return dict(row, span_end=row["source_chars"], chunk_id=sha256(json.dumps(key).encode()).hexdigest())


def complete_lexical(repository, scope, candidates):
    """After ranking, expand only matching native excerpts, never an arbitrary ID."""
    result = []
    with repository._connection() as db:
        db.execute("BEGIN")
        protected = set(repository._admission_protected_sources(db, scope))
        for candidate in candidates:
            item = candidate.item
            evidence = SourceEvidence.for_stored_event(item)
            if (evidence is None or evidence.source_chars > MAX_SOURCE_WINDOW_CHARS
                    or item.metadata.get("event_type") != "agent.memory"
                    or candidate.source_event_ids != (item.id,)):
                continue
            row = read_event(db, scope, item.id, protected, whole=True)
            if (row is None or evidence.revision != row["source_revision"]
                    or not evidence.matches_source(item.text, row["content"])):
                continue
            if not item.metadata.get("excerpt"):
                result.append(candidate)
                continue
            metadata = {"event_type": row["event_type"], "source_event_ids": (item.id,),
                        "matched_source_span": evidence.span.to_metadata(), **spans.lineage(row)}
            result.append(replace(candidate, item=replace(item, text=row["content"], metadata=metadata)))
    return tuple(result)
