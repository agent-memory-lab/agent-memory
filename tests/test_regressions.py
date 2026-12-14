from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

import pytest

from agent_memory import (
    ForgetMode,
    ForgetRequest,
    MemoryEvent,
    MemoryScope,
    ScopeLevel,
    build_local_kernel,
)


def run(coroutine):
    return asyncio.run(coroutine)


def test_duplicate_event_claim_keys_are_deduplicated(tmp_path) -> None:
    async def scenario() -> None:
        kernel = build_local_kernel(tmp_path / "memory.db")
        await kernel.initialize()
        scope = MemoryScope("tenant-a", user_id="user-a", session_id="session-a")

        event = MemoryEvent(
            scope,
            "agent.message",
            "Duplicate claim key extraction payload.",
            metadata={
                "claims": [
                    {
                        "key": "contact.preference",
                        "value": "email",
                        "text": "Use email",
                        "scope": "user",
                    },
                    {
                        "key": "contact.preference",
                        "value": "sms",
                        "text": "Use SMS",
                        "scope": "user",
                    },
                    {"key": "other.key", "value": "ok", "text": "Different key", "scope": "user"},
                ]
            },
        )
        result = await kernel.ingest_event(event)

        assert len(result.claim_ids) == 2
        state = await kernel.get_state(scope)
        assert len(state) == 2
        assert {claim.key for claim in state} == {"contact.preference", "other.key"}
        assert next(claim for claim in state if claim.key == "contact.preference").value == "email"

    run(scenario())


def test_forget_targeted_event_partial_source_removal_does_not_delete_claim(tmp_path) -> None:
    async def scenario() -> None:
        kernel = build_local_kernel(tmp_path / "memory.db")
        await kernel.initialize()
        scope = MemoryScope("tenant-a", user_id="user-a", session_id="session-a")

        first = MemoryEvent(
            scope,
            "agent.message",
            "Preference is email.",
            metadata={
                "claims": [
                    {
                        "key": "contact.preference",
                        "value": "email",
                        "text": "Use email.",
                        "scope": "user",
                    }
                ]
            },
        )
        second = MemoryEvent(
            scope,
            "agent.message",
            "Preference is still email.",
            metadata={
                "claims": [
                    {
                        "key": "contact.preference",
                        "value": "email",
                        "text": "Use email.",
                        "scope": "user",
                    }
                ]
            },
        )
        await kernel.ingest_event(first)
        await kernel.ingest_event(second)

        before = await kernel.get_state(scope)
        assert len(before) == 1
        assert before[0].provenance.source_event_ids == (first.id, second.id)

        result = await kernel.forget(
            ForgetRequest(scope=scope, memory_ids=(first.id,), mode=ForgetMode.ERASE)
        )
        assert result.affected_events == 1
        assert result.affected_claims == 0

        after = await kernel.get_state(scope)
        assert len(after) == 1
        assert after[0].provenance.source_event_ids == (second.id,)

    run(scenario())


def test_forget_targeted_event_removes_orphan_claim(tmp_path) -> None:
    async def scenario() -> None:
        kernel = build_local_kernel(tmp_path / "memory.db")
        await kernel.initialize()
        scope = MemoryScope("tenant-a", user_id="user-a", session_id="session-a")

        event = MemoryEvent(
            scope,
            "agent.message",
            "Single-source claim.",
            metadata={
                "claims": [
                    {
                        "key": "contact.preference",
                        "value": "sms",
                        "text": "Use SMS.",
                        "scope": "user",
                    }
                ]
            },
        )
        await kernel.ingest_event(event)
        assert len(await kernel.get_state(scope)) == 1

        result = await kernel.forget(
            ForgetRequest(scope=scope, memory_ids=(event.id,), mode=ForgetMode.ERASE)
        )
        assert result.affected_events == 1
        assert result.affected_claims == 1
        assert not await kernel.get_state(scope)

    run(scenario())


@pytest.mark.parametrize("latest_version", [None, 1, 3], ids=["race", "first", "third"])
def test_multiple_kernels_can_ingest_same_key_without_multiple_active_claims(
    tmp_path, latest_version
) -> None:
    async def scenario() -> None:
        db_path = tmp_path / "memory.db"
        left = build_local_kernel(db_path)
        right = build_local_kernel(db_path)
        await left.initialize()
        await right.initialize()

        scope = MemoryScope("tenant-a", user_id="user-a", session_id="session-a")

        async def ingest_with(kernel, value: str) -> None:
            await kernel.ingest_event(
                MemoryEvent(
                    scope,
                    "agent.message",
                    f"Value: {value}",
                    occurred_at=datetime(2025, 1, 1, 0, 0, int(value), tzinfo=UTC),
                    metadata={
                        "claims": [
                            {
                                "key": "contact.preference",
                                "value": value,
                                "text": f"Use {value}.",
                                "scope": "user",
                            }
                        ]
                    },
                )
            )

        # gather schedules tasks concurrently, it does not order their commits.
        # Exercise the unconstrained race and both known orders for the latest
        # effective value. Earlier facts arriving later must not displace it.
        if latest_version is None:
            await asyncio.gather(
                *(ingest_with(left, value) for value in "123"),
                *(ingest_with(right, value) for value in "456"),
            )
        else:
            if latest_version == 1:
                await ingest_with(right, "6")
            await asyncio.gather(ingest_with(right, "4"), ingest_with(right, "5"))
            if latest_version == 3:
                await ingest_with(right, "6")
            await asyncio.gather(*(ingest_with(left, value) for value in "123"))

        state = await left.get_state(scope)
        assert len(state) == 1
        # Effective-time order need not match concurrent transaction order.
        assert state[0].value == "6"
        if latest_version is not None:
            assert state[0].version == latest_version
        with closing(sqlite3.connect(db_path)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT * FROM claims WHERE claim_key = ? ORDER BY version",
                ("contact.preference",),
            ).fetchall()
        assert [row["version"] for row in rows] == list(range(1, 7))
        values = [json.loads(row["value_json"]) for row in rows]
        assert set(values) == set("123456")
        latest = rows[values.index("6")]
        assert (state[0].id, state[0].version) == (latest["id"], latest["version"])
        if latest_version is not None:
            assert set(values[:3]) == set("456")
            assert set(values[3:]) == set("123")
        assert [row["status"] for row in rows] == ["superseded"] * 5 + ["active"]
        assert rows[0]["supersedes"] is None
        assert rows[-1]["superseded_by"] is None
        for previous, current in zip(rows, rows[1:], strict=False):
            assert current["supersedes"] == previous["id"]
            assert previous["superseded_by"] == current["id"]

    run(scenario())


def test_initialize_migrates_duplicate_active_claim_rows_and_repairs_uniqueness(tmp_path) -> None:
    async def scenario() -> None:
        db_path = tmp_path / "memory.db"
        base = build_local_kernel(db_path)
        await base.initialize()
        scope = MemoryScope("tenant-a", user_id="user-a", session_id="session-a")

        claim_event = MemoryEvent(
            scope,
            "agent.message",
            "Preference is email.",
            metadata={
                "claims": [
                    {
                        "key": "contact.preference",
                        "value": "email",
                        "text": "Use email.",
                        "scope": "user",
                    }
                ]
            },
        )
        await base.ingest_event(claim_event)
        base_scope = scope.project(ScopeLevel.USER).partition_key()

        with closing(sqlite3.connect(db_path)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("DROP INDEX IF EXISTS claims_current_idx")
            row = connection.execute(
                """
                INSERT INTO claims (
                    id, partition_key, tenant_id, namespace, user_id, agent_id, workspace_id,
                    session_id, claim_key, value_json, text, confidence, importance,
                    status, provenance_json, valid_from, valid_to, created_at, version,
                    supersedes, superseded_by, archived_at
                )
                SELECT
                    ?, partition_key, tenant_id, namespace, user_id, agent_id, workspace_id,
                    session_id, claim_key, value_json, text, confidence, importance,
                    status, provenance_json, valid_from, valid_to, created_at, version,
                    supersedes, superseded_by, archived_at
                FROM claims
                WHERE id = (SELECT id FROM claims LIMIT 1)
                """,
                (str(claim_event.id) + "-duplicate",),
            ).rowcount
            if row == 0:
                raise AssertionError("missing base claim row for duplicate injection")

        reloaded = build_local_kernel(db_path)
        await reloaded.initialize()
        claims = await reloaded.get_state(scope)
        assert len(claims) == 1
        with closing(sqlite3.connect(db_path)) as connection:
            connection.row_factory = sqlite3.Row
            count = connection.execute(
                """
                SELECT COUNT(*) AS total
                FROM claims
                WHERE partition_key = ? AND claim_key = ? AND status = 'active'
                """,
                (base_scope, "contact.preference"),
            ).fetchone()["total"]
            assert count == 1

    run(scenario())
