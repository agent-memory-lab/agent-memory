"""SQLite connections for the shared transactional ontology operations."""

import sqlite3
from contextlib import closing
from pathlib import Path

from .queries import ontology_instant
from .sql_store import (
    SQLOntologyStore,
)
from .sql_store import (
    _intervals_overlap as _intervals_overlap,  # Compatibility for the original store module.
)
from .sql_store import (
    _stored_object as _stored_object,
)
from .sql_store import (
    _visible_scope_partitions as _visible_scope_partitions,
)


class SQLiteOntologyStore(SQLOntologyStore):
    """Optional local ontology index using Python's standard library."""

    def __init__(self, database_path: str | Path) -> None:
        self._database_path = Path(database_path)

    def _connect(self):
        self._database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._database_path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.create_function("ontology_instant", 1, ontology_instant, deterministic=True)
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        return connection

    def _initialize_sync(self):
        super()._initialize_sync()
        # Install all counters and triggers together, including on existing
        # files. No backfill is needed: an untouched range starts at zero.
        with closing(self._connect()) as connection, connection:
            self._begin_write(connection)
            connection.execute(
                "CREATE TABLE IF NOT EXISTS ontology_identity_epochs ("
                "partition_key TEXT NOT NULL, ontology_id TEXT NOT NULL, "
                "ontology_version TEXT NOT NULL, epoch INTEGER NOT NULL "
                "CHECK(typeof(epoch) = 'integer' AND epoch > 0), "
                "PRIMARY KEY (partition_key, ontology_id, ontology_version))"
            )
            moved = (
                "OLD.partition_key IS NOT NEW.partition_key OR "
                "OLD.ontology_id IS NOT NEW.ontology_id OR "
                "OLD.ontology_version IS NOT NEW.ontology_version"
            )
            changed = " OR ".join(
                f"OLD.{field} IS NOT NEW.{field}" for field in (
                    "entity_id", "class_id", "label", "aliases_json",
                    "source_event_ids_json", "archived_at",
                )
            )
            # The old range must also change if a row ever moves. Skip
            # same-content UPDATEs so replaying a projection is idempotent.
            for event, row, predicate in (
                ("INSERT", "NEW", "1"),
                ("DELETE", "OLD", "1"),
                ("UPDATE", "NEW", f"{moved} OR {changed}"),
                ("UPDATE", "OLD", moved),
            ):
                connection.execute(
                    f"CREATE TRIGGER IF NOT EXISTS identity_epoch_{event}_{row} "
                    f"AFTER {event} ON ontology_entities WHEN {predicate} BEGIN "
                    "INSERT INTO ontology_identity_epochs "
                    "(partition_key, ontology_id, ontology_version, epoch) "
                    f"VALUES ({row}.partition_key, {row}.ontology_id, {row}.ontology_version, 1) "
                    "ON CONFLICT(partition_key, ontology_id, ontology_version) "
                    "DO UPDATE SET epoch=epoch+1; END"
                )

    def _begin_write(self, connection):
        connection.execute("BEGIN IMMEDIATE")

    def _assertion_columns(self, connection):
        return {row["name"] for row in connection.execute(
            "PRAGMA table_info(ontology_assertions)"
        ).fetchall()}

    def _timestamp_sql(self, expression):
        return f"ontology_instant({expression})"
