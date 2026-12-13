"""Native recovery fencing for V8. Metadata only; deletion uses PurgeRestore.

The host must enter recovery before exposing an offline backup. The recovery ID
comes from outside that backup and is new for each physical restore, not restart.
Persisting a pending marker cannot detect a backup that the host never declares.
"""

from uuid import uuid4

from .retention import RetentionError


def _exists(db, table):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,),
    ).fetchone() is not None


def read_state(db):
    if not _exists(db, "retention_restore_state"):
        return None
    row = db.execute(
        "SELECT recovery_id, state FROM retention_restore_state WHERE singleton=1"
    ).fetchone()
    if row is None:
        raise RetentionError("purge_restore_state_unavailable")
    return tuple(row)


def require_generation(db, generation, *, ready=True):
    state = read_state(db)
    if state is None:
        if generation is not None:
            raise RetentionError("purge_restore_not_started")
        return None
    if generation is None or state[0] != generation:
        raise RetentionError("purge_restore_generation_mismatch")
    if ready and state[1] != "ready":
        raise RetentionError("purge_restore_not_ready")
    return state


def begin(db, generation):
    db.execute(
        "CREATE TABLE IF NOT EXISTS retention_restore_state ("
        "singleton INTEGER PRIMARY KEY CHECK(singleton=1), recovery_id TEXT NOT NULL, "
        "state TEXT NOT NULL CHECK(state IN ('pending','ready')))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS retention_restore_attempts ("
        "recovery_id TEXT PRIMARY KEY)"
    )
    row = db.execute(
        "SELECT recovery_id,state FROM retention_restore_state WHERE singleton=1"
    ).fetchone()
    if row and row[0] == generation:
        return row[1]
    if db.execute(
        "SELECT 1 FROM retention_restore_attempts WHERE recovery_id=?", (generation,),
    ).fetchone():
        raise RetentionError("purge_restore_generation_superseded")
    db.execute("INSERT INTO retention_restore_attempts VALUES(?)", (generation,))
    # Keep existing request registrations: recovery does not erase dedupe history.
    # Changing store identity also invalidates accepted tickets in the backup.
    if _exists(db, "research_delivery_store"):
        db.execute("UPDATE research_delivery_store SET store_id=?", (uuid4().hex,))
    if _exists(db, "research_delivery_access"):
        db.execute("UPDATE research_delivery_access SET allowed=0,generation=generation+1")
    db.execute(
        "INSERT INTO retention_restore_state VALUES(1,?,'pending') "
        "ON CONFLICT(singleton) DO UPDATE SET recovery_id=excluded.recovery_id,state='pending'",
        (generation,),
    )
    return "pending"


def require_covered_partitions(db, keys):
    # Registered empty ranges and inherited partitions are dependencies too.
    for table in ("events", "research_census_epochs", "retention_purge_heads"):
        if _exists(db, table) and any(
            row[0] not in keys for row in db.execute(f"SELECT DISTINCT partition_key FROM {table}")
        ):
            raise RetentionError("purge_restore_partition_not_pinned")


def complete(db, generation):
    require_generation(db, generation, ready=False)
    db.execute("UPDATE retention_restore_state SET state='ready' WHERE singleton=1")
    return "ready"


def require_purge_identities(db, key):
    """A journal position alone cannot prove a backup contains a deleted revision.

    Targeted purges name a memory ID, not its source/revision or dedupe key.
    An erased record leaves a native tombstone, an archived one its own row.
    Never infer which source an unknown ID replaced from a similar old row.
    """
    missing = db.execute(
        """SELECT 1 FROM retention_purges AS p
           WHERE p.partition_key=? AND p.all_in_scope=0
             AND NOT EXISTS (
                 SELECT 1 FROM memory_tombstones AS t
                 WHERE t.partition_key=p.partition_key AND t.id=p.source_event_id
                   AND t.memory_table IN ('events','claims','artifacts'))
             AND (p.mode<>'archive' OR NOT EXISTS (
                 SELECT 1 FROM events WHERE partition_key=p.partition_key
                    AND id=p.source_event_id AND archived_at IS NOT NULL
                 UNION ALL SELECT 1 FROM claims WHERE partition_key=p.partition_key
                    AND id=p.source_event_id AND archived_at IS NOT NULL
                 UNION ALL SELECT 1 FROM artifacts WHERE partition_key=p.partition_key
                    AND id=p.source_event_id AND archived_at IS NOT NULL))
           LIMIT 1""",
        (key,),
    ).fetchone()
    if missing is not None:
        raise RetentionError("purge_restore_identity_missing")
