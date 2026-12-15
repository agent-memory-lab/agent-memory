"""Bounded SQLite admission history reads during the original forget transaction."""

import asyncio
import json
from dataclasses import asdict, replace

import pytest

from agent_memory.domain import ForgetMode, ForgetRequest, MemoryEvent, MemoryScope, canonical_json
from agent_memory.sqlite import SQLiteMemoryRepository

SCOPE = MemoryScope("tenant", session_id="s")
STAMP = "2026-01-01T00:00:00+00:00"


@pytest.fixture
def db(tmp_path):
    store = SQLiteMemoryRepository(tmp_path / "history.db")

    async def prepare():
        await store.initialize()
        async with store.unit_of_work() as uow:
            for key in ("main", "removed"):
                await uow.append_event(MemoryEvent(SCOPE, "message", key, id=key))

    asyncio.run(prepare())
    with store._connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        yield store, connection
        connection.rollback()


def seed(conn, key, history, *, scope=SCOPE, slot=None):
    partition = scope.partition_key()
    conn.execute(
        "INSERT INTO admission_records VALUES (?,?,?,?,?,?,?,?)",
        (key, partition, "main", slot or key, canonical_json(asdict(scope)),
         canonical_json(history[-1]), len(history), STAMP),
    )
    conn.executemany(
        "INSERT INTO admission_versions VALUES (?,?,?,?,?)",
        ((key, n, partition, canonical_json(value), STAMP)
         for n, value in enumerate(history, 1)),
    )


def read_versions(conn, key):
    return [tuple(row) for row in conn.execute(
        "SELECT record_id, version, payload_json FROM admission_versions "
        "WHERE record_id = ? ORDER BY version", (key,),
    )]


def forget(store, conn):
    statements = []
    conn.set_trace_callback(statements.append)
    try:
        claims = store._forget_admission_records(
            conn, ForgetRequest(SCOPE, ("removed",), mode=ForgetMode.ERASE)
        )
    finally:
        conn.set_trace_callback(None)
    assert conn.in_transaction
    reads = [s for s in statements if s.startswith("SELECT") and "FROM admission_versions" in s]
    return claims, reads


@pytest.mark.parametrize(("size", "queries"), [(0, 0), (1, 1), (32, 1), (128, 1), (129, 2)])
def test_scope_and_query_count_across_record_pages(db, size, queries):
    store, conn = db
    prior = {"source_event_ids": ["removed"], "claim_id": "prior"}
    latest = {"claim_id": "current", "transitions": [{"start_support": None}]}
    for i in range(size):
        seed(conn, f"id-{i:03}", [prior if i == size - 1 else {}, latest])
    # Deliberately give out-of-scope snapshots the same dependency and slot.
    seed(conn, "outsider", [prior], scope=replace(SCOPE, tenant_id="other"), slot="id-000")
    seed(conn, "separate", [prior], scope=replace(SCOPE, namespace="other"), slot="id-000")
    seed(conn, "terminal", [prior, {"deleted": True}])
    before = {key: read_versions(conn, key) for key in ("outsider", "separate", "terminal")}
    claims, reads = forget(store, conn)
    assert len(reads) == queries
    assert claims == ({"prior", "current"} if size else set())
    for key, versions in before.items():
        assert all(key not in sql for sql in reads)
        assert read_versions(conn, key) == versions
    if size:
        # The final record lost its historical source. Every earlier record
        # depends on the same published claim, including across page boundaries.
        assert not conn.execute(
            "SELECT 1 FROM admission_versions WHERE record_id LIKE 'id-%'"
        ).fetchone()


def test_paged_history_matches_point_reads_and_scrubs_before_closure(db):
    store, conn = db
    support = {"transitions": [{"end_support": {"source_event_id": "removed"}}]}
    scrubbed = {"transitions": [{"end_support": None, "end_support_status": "unavailable"}]}
    history = [{"v": n} for n in range(255)] + [support, support]
    seed(conn, "long", history)
    seed(conn, "short", [support, scrubbed])
    seed(conn, "linked", [{"source_event_id": "removed"}], slot="shared")
    seed(conn, "sibling", [{"claim_id": "also-removed"}], slot="shared")
    keys = ("short", "sibling", "long", "linked")
    expected = [row for key in sorted(keys) for row in read_versions(conn, key)]
    assert [tuple(r) for r in store._admission_dependency_versions(conn, keys)] == expected
    conn.execute("SAVEPOINT before_forget")
    claims, reads = forget(store, conn)
    assert len(reads) == 2 and claims == {"also-removed"}
    assert not read_versions(conn, "sibling") and not read_versions(conn, "linked")
    for key, expected_history in (
        ("long", history[:255] + [scrubbed] * 3), ("short", [scrubbed] * 3),
    ):
        assert [json.loads(row[2]) for row in read_versions(conn, key)] == expected_history
    conn.execute("ROLLBACK TO before_forget")
    assert [row for key in sorted(keys) for row in read_versions(conn, key)] == expected
