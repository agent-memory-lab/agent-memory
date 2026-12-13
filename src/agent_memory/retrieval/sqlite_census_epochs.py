"""Opt-in invalidation for closed, registered native event collections.

Track only an explicit host registration, including empty partitions. Writers
use the native partition key, which must agree with the scope columns. No
event IDs, bodies or answers are stored here. The counters survive erasure.
"""

from contextlib import closing

from .fact_lookup import visible_partitions

_TABLE = """
CREATE TABLE IF NOT EXISTS research_census_epochs (
    partition_key TEXT NOT NULL,
    event_type TEXT NOT NULL,
    registration TEXT NOT NULL DEFAULT (lower(hex(randomblob(16)))),
    epoch INTEGER NOT NULL DEFAULT 0 CHECK(typeof(epoch) = 'integer' AND epoch >= 0),
    PRIMARY KEY (partition_key, event_type)
) WITHOUT ROWID
"""


def _triggers(table, prefix, columns):
    moved = "OLD.partition_key IS NOT NEW.partition_key OR OLD.event_type IS NOT NEW.event_type"
    changed = " OR ".join(
        f"OLD.{column} IS NOT NEW.{column}"
        for column in columns
    )
    for event, row, predicate in (
        ("INSERT", "NEW", "1"),
        ("DELETE", "OLD", "1"),
        ("UPDATE", "NEW", f"{moved} OR {changed}"),
        ("UPDATE", "OLD", moved),
    ):
        name = f"research_census_{prefix}{event}_{row}"
        yield name, (
            f"CREATE TRIGGER {name} AFTER {event} ON {table} WHEN {predicate} BEGIN "
            "UPDATE research_census_epochs SET epoch=epoch+1 "
            f"WHERE partition_key={row}.partition_key AND event_type={row}.event_type; END"
        )


_TRIGGERS = dict(_triggers("events", "", (
    "id", "content", "content_hash", "occurred_at", "archived_at", "metadata_json",
    "sensitivity", "retention_class", "actor", "source_uri",
)))
_REVISIONS = "research_census_revisions"
_REVISION_TRIGGERS = dict(_triggers(
    _REVISIONS, "revision_", ("source_key", "revision", "event_id", "is_current"),
))


def _installed(connection, table):
    return dict(connection.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? "
        "AND name GLOB 'research_census_*'", (table,),
    ))


def _install(connection, table, expected):
    installed = _installed(connection, table)
    if installed == expected:
        return
    if any(expected.get(name) != sql for name, sql in installed.items()):
        raise ValueError("census_trigger_definition_mismatch")
    # Reinstalling a missing trigger cannot certify the intervening history.
    connection.execute(
        "UPDATE research_census_epochs SET registration=lower(hex(randomblob(16)))"
    )
    for name, sql in expected.items():
        if name not in installed:
            connection.execute(sql)


def register_ranges(
    repository, scope, event_types, *, revisions=False, restricted=False, recovery_generation=None,
):
    """Call during host setup, before issuing receipts. Repeatable across restarts."""
    keys = tuple(sorted(visible_partitions(scope)))
    with closing(repository._connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        from ..operations.sqlite_restore_state import require_generation

        require_generation(connection, recovery_generation)
        connection.execute(_TABLE)
        if restricted:
            connection.execute(
                "CREATE INDEX IF NOT EXISTS research_census_visible_events ON "
                "events(partition_key, event_type, occurred_at, id) WHERE archived_at IS NULL"
            )
        if revisions:
            from .sqlite_census_revisions import initialize

            initialize(connection)
            _install(connection, _REVISIONS, _REVISION_TRIGGERS)
        _install(connection, "events", _TRIGGERS)
        connection.executemany(
            "INSERT INTO research_census_epochs(partition_key, event_type) VALUES (?, ?) "
            "ON CONFLICT(partition_key, event_type) DO NOTHING",
            ((key, kind) for key in keys for kind in event_types),
        )
    return keys


def versions(connection, keys, event_type, *, revisions=False):
    """Read within the *same* transaction as the complete census, even for zero rows."""
    if not connection.in_transaction or _installed(connection, "events") != _TRIGGERS:
        return None
    if revisions and _installed(connection, _REVISIONS) != _REVISION_TRIGGERS:
        return None
    placeholders = ",".join("?" for _ in keys)
    rows = connection.execute(
        "SELECT partition_key, registration, epoch FROM research_census_epochs "
        f"WHERE partition_key IN ({placeholders}) AND event_type=? ORDER BY partition_key",
        (*keys, event_type),
    ).fetchall()
    if tuple(row[0] for row in rows) != keys:
        return None
    return tuple(tuple(row) for row in rows)
