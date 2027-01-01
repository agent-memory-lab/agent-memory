"""PostgreSQL implementation of the native single-group read port."""

from agent_memory.retrieval.fact_lookup import (
    FactGroupOverflow,
    FactSnapshot,
    attach_source_quote,
    authorized_snapshot,
    project_group,
    validate_fact_pair,
    visible_partitions,
)

from . import admission
from .temporal_history import PostgresClaimHistory


async def read_fact_group(repository, scope, group, valid_at, known_at):
    async with repository.pool.connection() as conn, conn.transaction():
        await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return await _read_fact_group(conn, repository, scope, group, valid_at, known_at)


async def read_fact_pair(repository, scope, groups, valid_at, known_at):
    """Use one repeatable-read transaction for both complete authority groups."""
    validate_fact_pair(scope, groups)
    async with repository.pool.connection() as conn, conn.transaction():
        await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return (
            await _read_fact_group(conn, repository, scope, groups[0], valid_at, known_at),
            await _read_fact_group(conn, repository, scope, groups[1], valid_at, known_at),
        )


async def _read_fact_group(conn, repository, scope, group, valid_at, known_at):
    projected = scope.project(group.scope_level)
    key = group.key(scope)
    if group.claim_key:
        claims = await PostgresClaimHistory(repository).read(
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
            records = await admission.read_snapshot(
                conn, projected, known_at=known_at, slot_key=key
            )
        except FactGroupOverflow:
            return FactSnapshot((), records_read=1025, partial_reason="group_capacity")
        claims, info, rows, versions = project_group(records, valid_at, known_at)
    if not claims:
        return FactSnapshot((), info, rows, versions)
    cursor = await conn.execute(
        "SELECT id FROM agent_memory_claims WHERE partition_key=%s AND archived_at IS NULL "
        "AND id=ANY(%s)",
        (projected.partition_key(), [c.id for c in claims]),
    )
    live = {r["id"] for r in await cursor.fetchall()}
    ids = sorted({i for c in claims for i in c.provenance.source_event_ids})
    cursor = await conn.execute(
        "SELECT id FROM agent_memory_events WHERE tenant_id=%s AND namespace=%s "
        "AND archived_at IS NULL AND id=ANY(%s)",
        (scope.tenant_id, scope.namespace, ids),
    )
    sources = {r["id"] for r in await cursor.fetchall()}
    if group.claim_key and sources:
        sources -= await _protected(conn, scope, sources)
    snapshot = authorized_snapshot(group, claims, info, rows, versions, live, sources)
    if not group.claim_key or not snapshot.claims or not snapshot.claims[0].text.strip():
        return snapshot
    # A promoted Claim can remain authorized outside its raw source scope.
    # Only return quote coordinates for a visible, current source.
    claim = snapshot.claims[0]
    where, params = repository._visible_scope_clause(scope)
    cursor = await conn.execute(
        "SELECT id, content_hash, event_type, partition_key, metadata_json, "
        "strpos(content,%s) AS position, content=%s AS whole_source "
        "FROM agent_memory_events "
        f"WHERE {where} "
        "AND archived_at IS NULL AND id=ANY(%s) AND strpos(content,%s)>0 "
        "ORDER BY whole_source DESC, id LIMIT 1",
        (claim.text, claim.text, *params, list(claim.provenance.source_event_ids), claim.text),
    )
    return attach_source_quote(group, snapshot, await cursor.fetchone())


async def _protected(conn, scope, sources):
    parts = visible_partitions(scope)
    cursor = await conn.execute(
        """
        WITH RECURSIVE lineage(root, id) AS (
            SELECT id, id FROM unnest(%s::text[]) id
            UNION
            SELECT l.root, j.value #>> '{}' FROM lineage l JOIN agent_memory_events e ON e.id=l.id
            CROSS JOIN LATERAL jsonb_array_elements(CASE
              WHEN jsonb_typeof(e.metadata_json->'source_event_ids')='array'
              THEN e.metadata_json->'source_event_ids' ELSE '[]'::jsonb END) j
            WHERE e.partition_key=ANY(%s) AND jsonb_typeof(j.value)='string'
        )
        SELECT DISTINCT l.root FROM lineage l WHERE
            EXISTS (SELECT 1 FROM agent_memory_events e WHERE e.id=l.id
                    AND e.partition_key=ANY(%s)
                    AND e.event_type IN ('memory.atom','memory.atom.verification'))
            OR EXISTS (SELECT 1 FROM agent_memory_admission_tombstones t
                       WHERE t.event_id=l.id AND t.partition_key=ANY(%s))
            OR EXISTS (SELECT 1 FROM agent_memory_admission_records r
                       WHERE r.partition_key=ANY(%s) AND (r.event_id=l.id OR
                         (jsonb_path_query_array(r.payload_json, '$.**.source_event_id') ||
                          jsonb_path_query_array(r.payload_json, '$.**.source_event_ids[*]'))
                          @> jsonb_build_array(l.id)))
        """,
        (sorted(sources), parts, parts, parts, parts),
    )
    return {r["root"] for r in await cursor.fetchall()}
