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


def _triggers():
    moved = "OLD.partition_key IS NOT NEW.partition_key OR OLD.event_type IS NOT NEW.event_type"
    changed = " OR ".join(
        f"OLD.{column} IS NOT NEW.{column}"
        for column in (
            "id", "content", "content_hash", "occurred_at", "archived_at", "metadata_json",
            "sensitivity", "retention_class", "actor", "source_uri",
        )
    )
    for event, row, predicate in (
        ("INSERT", "NEW", "1"),
        ("DELETE", "OLD", "1"),
        ("UPDATE", "NEW", f"{moved} OR {changed}"),
        ("UPDATE", "OLD", moved),
    ):
        name = f"research_census_{event}_{row}"
        yield name, (
            f"CREATE TRIGGER {name} AFTER {event} ON events WHEN {predicate} BEGIN "
            "UPDATE research_census_epochs SET epoch=epoch+1 "
            f"WHERE partition_key={row}.partition_key AND event_type={row}.event_type; END"
        )


_TRIGGERS = dict(_triggers())


def _installed(connection):
    return dict(connection.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name='events' "
        "AND name GLOB 'research_census_*'"
    ))


def register_ranges(repository, scope, event_types):
    """Call during host setup, before issuing receipts. Repeatable across restarts."""
    keys = tuple(sorted(visible_partitions(scope)))
    with closing(repository._connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(_TABLE)
        installed = _installed(connection)
        if installed != _TRIGGERS:
            if any(_TRIGGERS.get(name) != sql for name, sql in installed.items()):
                raise ValueError("census_trigger_definition_mismatch")
            # Reinstalling a missing trigger cannot certify the intervening history.
            connection.execute(
                "UPDATE research_census_epochs SET registration=lower(hex(randomblob(16)))"
            )
            for name, sql in _TRIGGERS.items():
                if name not in installed:
                    connection.execute(sql)
        connection.executemany(
            "INSERT INTO research_census_epochs(partition_key, event_type) VALUES (?, ?) "
            "ON CONFLICT(partition_key, event_type) DO NOTHING",
            ((key, kind) for key in keys for kind in event_types),
        )
    return keys


def versions(connection, keys, event_type):
    """Read within the *same* transaction as the complete census, even for zero rows."""
    if not connection.in_transaction or _installed(connection) != _TRIGGERS:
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
