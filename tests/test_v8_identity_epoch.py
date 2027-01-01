"""A reviewed SQLite range cannot silently return to a prior identity version."""

import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from agent_memory.ontology.sql_store import SQLOntologyStore
from agent_memory.ontology.store import SQLiteOntologyStore


class IdentityEpochTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "index.sqlite"
        self.store = SQLiteOntologyStore(self.path)
        self.db = self.enterContext(closing(sqlite3.connect(self.path, timeout=0)))

    def epoch(self, partition="alpha", version="1"):
        row = self.db.execute(
            "SELECT epoch FROM ontology_identity_epochs WHERE partition_key=? "
            "AND ontology_id='project' AND ontology_version=?", (partition, version),
        ).fetchone()
        return 0 if row is None else row[0]

    def insert(self, partition="alpha", version="1"):
        self.db.execute(
            "INSERT INTO ontology_entities "
            "(partition_key, ontology_id, ontology_version, entity_id, class_id, "
            "label, aliases_json, source_event_ids_json, archived_at) "
            "VALUES (?, 'project', ?, 'person:a', 'person', 'Alex', '[]', ?, NULL)",
            (partition, version, '["source"]'),
        )

    async def test_upgrade_existing_file_and_repeat_initialization(self):
        # Install only the old portable schema before upgrading this file.
        SQLOntologyStore._initialize_sync(self.store)
        with self.db:
            self.insert()
        await self.store.initialize()
        self.assertEqual(self.epoch(), 0)
        with self.db:
            self.db.execute("UPDATE ontology_entities SET label='Alexandra'")
        await self.store.initialize()
        self.assertEqual(self.epoch(), 1)
        self.assertEqual(self.db.execute("SELECT label FROM ontology_entities").fetchone()[0],
                         "Alexandra")

    async def test_empty_to_present_and_back_changes_the_version(self):
        await self.store.initialize()
        self.assertEqual(self.epoch(), 0)
        with self.db:
            self.insert()
        self.assertEqual(self.epoch(), 1)
        with self.db:
            self.db.execute("DELETE FROM ontology_entities")
        self.assertEqual(self.epoch(), 2)
        with self.db:
            self.insert()
        self.assertEqual(self.epoch(), 3)

    async def test_invalidating_one_range_leaves_others_valid(self):
        await self.store.initialize()
        with self.db:
            self.insert()
            self.insert("other")
            self.insert(version="2")
            self.db.execute("UPDATE ontology_entities SET label=label")
        self.assertEqual((self.epoch(), self.epoch("other"), self.epoch(version="2")), (1, 1, 1))
        with self.db:
            self.db.execute(
                "UPDATE ontology_entities SET partition_key='beta' "
                "WHERE partition_key='alpha' AND ontology_version='1'"
            )
        self.assertEqual((self.epoch(), self.epoch("beta")), (2, 1))
        self.assertEqual((self.epoch("other"), self.epoch(version="2")), (1, 1))

    async def test_writer_rollback_rolls_the_version_back_with_the_row(self):
        await self.store.initialize()
        with self.db:
            self.insert()
        self.db.execute("BEGIN IMMEDIATE")
        self.db.execute("UPDATE ontology_entities SET archived_at='2025-10-01'")
        self.assertEqual(self.epoch(), 2)
        self.db.rollback()
        self.assertEqual(self.epoch(), 1)
        self.assertIsNone(self.db.execute("SELECT archived_at FROM ontology_entities").fetchone()[0])
