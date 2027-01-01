"""Read one complete fact and verify its sources in the same SQLite snapshot."""

import json
from contextlib import closing

from .fact_lookup import (
    FactGroupOverflow,
    FactSnapshot,
    attach_source_quote,
    authorized_snapshot,
    project_group,
    validate_fact_pair,
    visible_partitions,
)
from .temporal_history import SQLiteClaimHistory


def read_fact_group(repository, scope, group, valid_at, known_at):
    # Do not drain unrelated lexical work on a point read.
    with closing(repository._connect()) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        return _read_fact_group(conn, repository, scope, group, valid_at, known_at)


def read_fact_pair(repository, scope, groups, valid_at, known_at):
    """Read both complete groups in one authority snapshot, not two transactions."""
    validate_fact_pair(scope, groups)
    with closing(repository._connect()) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        return tuple(
            _read_fact_group(conn, repository, scope, group, valid_at, known_at)
            for group in groups
        )


def _read_fact_group(conn, repository, scope, group, valid_at, known_at):
    projected = scope.project(group.scope_level)
    key = group.key(scope)
    if group.claim_key:
        claims = SQLiteClaimHistory(repository).read(
            conn,
            scope,
            valid_at,
            known_at,
            legacy_only=True,
            fact_key=(projected.partition_key(), key),
        )
        info = {"conflicts": [], "atom_support": {}}
        rows, versions = len(claims), 0
    else:
        try:
            records = repository._admission_snapshot(
                conn, projected, known_at=known_at, slot_key=key
            )
        except FactGroupOverflow:
            return FactSnapshot((), records_read=1025, partial_reason="group_capacity")
        claims, info, rows, versions = project_group(records, valid_at, known_at)
    if not claims:
        return FactSnapshot((), info, rows, versions)
    live = {
        r[0]
        for r in conn.execute(
            "SELECT id FROM claims WHERE partition_key=? AND archived_at IS NULL "
            "AND id IN (SELECT value FROM json_each(?))",
            (projected.partition_key(), json.dumps([c.id for c in claims])),
        )
    }
    ids = sorted({i for c in claims for i in c.provenance.source_event_ids})
    sources = {
        r[0]
        for r in conn.execute(
            "SELECT id FROM events WHERE tenant_id=? AND namespace=? AND archived_at IS NULL "
            "AND id IN (SELECT value FROM json_each(?))",
            (scope.tenant_id, scope.namespace, json.dumps(ids)),
        )
    }
    if group.claim_key and sources:
        sources -= _protected(conn, scope, sources)
    snapshot = authorized_snapshot(group, claims, info, rows, versions, live, sources)
    if not group.claim_key or not snapshot.claims or not snapshot.claims[0].text.strip():
        return snapshot
    # A promoted Claim can remain authorized outside its raw source scope.
    # Only return quote coordinates for a visible, current source.
    claim = snapshot.claims[0]
    where, params = repository._visible_scope_clause(scope)
    row = conn.execute(
        "SELECT id, content_hash, event_type, partition_key, metadata_json, "
        "instr(content,?) AS position, content=? AS whole_source "
        f"FROM events WHERE {where} "
        "AND archived_at IS NULL AND id IN (SELECT value FROM json_each(?)) "
        "AND instr(content,?)>0 ORDER BY whole_source DESC, id LIMIT 1",
        (
            claim.text,
            claim.text,
            *params,
            json.dumps(claim.provenance.source_event_ids),
            claim.text,
        ),
    ).fetchone()
    return attach_source_quote(group, snapshot, row)


def _protected(conn, scope, sources):
    # Follow only dependencies of selected sources. UNION terminates cycles.
    # Source references are maintained by the same transaction as admission writes.
    parts = json.dumps(visible_partitions(scope))
    return {
        r[0]
        for r in conn.execute(
            """
        WITH RECURSIVE partitions(k) AS (SELECT value FROM json_each(?)),
        lineage(root, id) AS (
            SELECT value, value FROM json_each(?)
            UNION
            SELECT l.root, j.value FROM lineage l JOIN events e ON e.id=l.id
            JOIN json_each(e.metadata_json, '$.source_event_ids') j
            WHERE e.partition_key IN partitions AND j.type='text'
              AND json_type(e.metadata_json, '$.source_event_ids')='array'
        )
        SELECT DISTINCT l.root FROM lineage l WHERE
            EXISTS (SELECT 1 FROM events e WHERE e.id=l.id AND e.partition_key IN partitions
                    AND e.event_type IN ('memory.atom','memory.atom.verification'))
            OR EXISTS (SELECT 1 FROM admission_tombstones t
                       WHERE t.event_id=l.id AND t.partition_key IN partitions)
            OR EXISTS (SELECT 1 FROM admission_records r
                       WHERE r.event_id=l.id AND r.partition_key IN partitions)
            OR EXISTS (SELECT 1 FROM admission_source_refs ref
                       JOIN admission_records r ON r.record_id=ref.record_id
                       WHERE ref.source_id=l.id AND r.partition_key IN partitions)
        """,
            (parts, json.dumps(sorted(sources))),
        )
    }


def initialize_source_references(conn):
    """Transactionally index nested source references, including terminal records."""
    existed = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='admission_source_refs'"
    ).fetchone()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS admission_source_refs (
            record_id TEXT NOT NULL REFERENCES admission_records(record_id) ON DELETE CASCADE,
            source_id TEXT NOT NULL, PRIMARY KEY(record_id,source_id)
        );
        CREATE INDEX IF NOT EXISTS admission_source_refs_source_idx
            ON admission_source_refs(source_id,record_id);
    """)

    # Keep the migration and both triggers on the exact same source-ID expression.
    def references(owner, rows):
        return f"""SELECT DISTINCT {owner}.record_id, j.value
                   FROM {rows}json_tree({owner}.payload_json) j
                   WHERE j.type='text' AND (j.key='source_event_id'
                   OR j.path GLOB '*.source_event_ids' OR j.path GLOB '*."source_event_ids"')"""

    extract = references("NEW", "")
    conn.executescript(f"""
        CREATE TRIGGER IF NOT EXISTS admission_refs_insert AFTER INSERT ON admission_records BEGIN
            INSERT INTO admission_source_refs {extract};
        END;
        CREATE TRIGGER IF NOT EXISTS admission_refs_update
        AFTER UPDATE OF payload_json ON admission_records BEGIN
            DELETE FROM admission_source_refs WHERE record_id=OLD.record_id;
            INSERT INTO admission_source_refs {extract};
        END;
    """)
    if not existed:
        extract = references("r", "admission_records r, ")
        conn.execute("INSERT INTO admission_source_refs " + extract)
