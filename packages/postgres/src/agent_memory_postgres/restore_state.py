"""Native PostgreSQL restore generation under a database/schema recovery lock.

Every native UoW takes the shared lock before namespace or row locks. Recovery
begin/complete take it exclusively from the start of their transaction, never by
upgrading a shared lock. Raw maintenance remains an explicitly trusted interface.
"""

from agent_memory.operations.restore_readiness import PARTITION_TABLES, validate_generation
from agent_memory.operations.retention import RetentionError


RESTORE_LOCK_PARAMS = ("agent-memory:restore:",)
RESTORE_LOCK_SQL = (
    "SELECT pg_advisory_xact_lock(hashtextextended("
    "%s || current_database() || ':' || current_schema(), 0))"
)
RESTORE_SHARED_LOCK_SQL = RESTORE_LOCK_SQL.replace(
    "pg_advisory_xact_lock(", "pg_advisory_xact_lock_shared("
)

async def lock(connection, *, exclusive=False):
    await connection.execute(
        RESTORE_LOCK_SQL if exclusive else RESTORE_SHARED_LOCK_SQL, RESTORE_LOCK_PARAMS,
    )


async def read_state(connection):
    cursor = await connection.execute(
        "SELECT recovery_id,state FROM agent_memory_retention_restore_state WHERE singleton=1"
    )
    row = await cursor.fetchone()
    if row is None:
        raise RetentionError("purge_restore_state_unavailable")
    if row["state"] == "unmanaged":
        return None
    return row["recovery_id"], row["state"]


async def require_generation(connection, generation, *, ready=True):
    return validate_generation(await read_state(connection), generation, ready=ready)


async def begin(connection, generation):
    current = await read_state(connection)
    if current and current[0] == generation:
        return current[1]
    cursor = await connection.execute(
        "SELECT 1 FROM agent_memory_retention_restore_attempts WHERE recovery_id=%s",
        (generation,),
    )
    if await cursor.fetchone() is not None:
        raise RetentionError("purge_restore_generation_superseded")
    await connection.execute(
        "INSERT INTO agent_memory_retention_restore_attempts VALUES (%s)", (generation,),
    )
    # Preserve purge receipts and request deduplication. A new generation revokes
    # serving authority; replay and current external grants remain separate.
    await connection.execute(
        "UPDATE agent_memory_census_store SET store_id=replace(gen_random_uuid()::text,'-','')"
    )
    await connection.execute(
        "UPDATE agent_memory_census_access SET allowed=false,generation=generation+1"
    )
    await connection.execute(
        "UPDATE agent_memory_retention_restore_state "
        "SET recovery_id=%s,state='pending' WHERE singleton=1", (generation,),
    )
    return "pending"


async def complete(connection, generation):
    await require_generation(connection, generation, ready=False)
    await connection.execute(
        "UPDATE agent_memory_retention_restore_state SET state='ready' WHERE singleton=1"
    )
    return "ready"


async def require_covered_partitions(connection, keys):
    # Empty producer/retention partitions and retained claims are dependencies
    # even when no event survives. These are core tables, present after migration.
    tables = (*PARTITION_TABLES, "consolidation_jobs", "census_epochs", "census_revisions")
    cursor = await connection.execute(
        "SELECT 1 WHERE " + " OR ".join(
            f"EXISTS (SELECT 1 FROM agent_memory_{table} "
            "WHERE NOT (partition_key = ANY(%(keys)s)))" for table in tables
        ),
        {"keys": list(keys)},
    )
    if await cursor.fetchone() is not None:
        raise RetentionError("purge_restore_partition_not_pinned")


async def require_purge_identities(connection, key):
    """A journal cursor does not identify a revision missing from an old backup."""
    cursor = await connection.execute(
        """SELECT 1 FROM agent_memory_retention_purges AS p
           WHERE p.partition_key=%s AND NOT p.all_in_scope
             AND NOT EXISTS (
                 SELECT 1 FROM agent_memory_memory_tombstones AS t
                 WHERE t.partition_key=p.partition_key AND t.id=p.source_event_id
                   AND t.memory_table IN ('events','claims','artifacts'))
             AND (p.mode<>'archive' OR NOT EXISTS (
                 SELECT 1 FROM agent_memory_events WHERE partition_key=p.partition_key
                    AND id=p.source_event_id AND archived_at IS NOT NULL
                 UNION ALL SELECT 1 FROM agent_memory_claims WHERE partition_key=p.partition_key
                    AND id=p.source_event_id AND archived_at IS NOT NULL
                 UNION ALL SELECT 1 FROM agent_memory_artifacts WHERE partition_key=p.partition_key
                    AND id=p.source_event_id AND archived_at IS NOT NULL))
           LIMIT 1""",
        (key,),
    )
    if await cursor.fetchone() is not None:
        raise RetentionError("purge_restore_identity_missing")
