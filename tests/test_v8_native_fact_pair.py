"""Real native pair snapshots for registered historical fields.

A captured read is not a reusable proof: a fresh pair must see intervening
changes even when the caller supplies exactly the same historical coordinates.
"""
import asyncio
import threading
from dataclasses import replace
from datetime import date

import pytest
import test_atom_admission as base
from test_v8_registered_date_binding import instant, seed, ACCEPT

from agent_memory.domain import ScopeLevel
from agent_memory.retrieval.fact_lookup import FactGroup
from agent_memory.sqlite import SQLiteMemoryRepository

store = base.store
GROUPS = (
    FactGroup(ScopeLevel.SESSION, claim_key="orion.switch.date"),
    FactGroup(ScopeLevel.SESSION, claim_key="orion.acceptance.date"),
)


def check(snapshot, expected, receipt):
    assert snapshot.partial_reason is None
    assert not snapshot.info["conflicts"]
    assert len(snapshot.claims) == 1
    claim = snapshot.claims[0]
    assert (claim.id, claim.value, claim.provenance.source_event_ids) == (
        receipt.claim_ids[0], expected, (receipt.event_id,),
    )
    quote = snapshot.source_quote
    assert quote["source_event_id"] == receipt.event_id
    assert quote["value_binding"] == "literal_value"
    assert quote["text"] == expected
    return date.fromisoformat(claim.value)


def test_pair_reads_exact_historical_fields_and_rejects_broadened_groups(store):
    async def run():
        async with store() as (engine, _, scope, clock):
            repo = engine.repository
            _, original, acceptance, correction = await seed(repo, scope, clock)
            for known, start, receipt, days in (
                (instant(10), "2025-09-01", original, 2),
                (instant(12), "2025-08-15", correction, 19),
            ):
                coords = dict(valid_at=instant(9, 3), known_at=known)
                left, right = await repo.read_fact_pair(scope, GROUPS, **coords)
                a = check(left, start, receipt)
                b = check(right, "2025-09-03", acceptance)
                assert (b - a).days == days
                reverse = await repo.read_fact_pair(scope, GROUPS[::-1], **coords)
                assert reverse == (right, left)
            other_scope = replace(scope, session_id="other")
            isolated = await repo.read_fact_pair(other_scope, GROUPS, **coords)
            assert all(not item.claims and item.source_quote is None for item in isolated)
            for invalid in (
                (GROUPS[0],), (GROUPS[0], GROUPS[0]), list(GROUPS),
                (replace(GROUPS[0], scope_level=ScopeLevel.USER), GROUPS[1]),
                (replace(GROUPS[0], value_template="switch {value}"), GROUPS[1]),
                (FactGroup(ScopeLevel.SESSION, "orion", "switch"), GROUPS[1]),
            ):
                with pytest.raises(ValueError, match="two_distinct_local_plain_fact_groups_required"):
                    await repo.read_fact_pair(scope, invalid, **coords)

    asyncio.run(run())


@pytest.mark.parametrize("change", ["erase", "correction"])
def test_pair_keeps_one_snapshot_during_a_real_second_field_commit(store, monkeypatch, change):
    async def run():
        async with store() as (engine, _, scope, clock):
            repo = engine.repository
            memory, _, acceptance, correction = await seed(repo, scope, clock)
            coords = dict(valid_at=instant(9, 3), known_at=instant(12))

            if isinstance(repo, SQLiteMemoryRepository):
                from agent_memory.retrieval import sqlite_fact_lookup as lookup

                captured, release = threading.Event(), threading.Event()
                read = lookup._read_fact_group

                def pause(conn, repository, read_scope, group, *axes):
                    result = read(conn, repository, read_scope, group, *axes)
                    if group == GROUPS[0] and not captured.is_set():
                        captured.set()
                        if not release.wait(10):
                            raise TimeoutError("writer did not finish")
                    return result

                async def wait_captured():
                    assert await asyncio.to_thread(captured.wait, 10)

            else:
                from agent_memory_postgres import fact_lookup as lookup

                captured, release = asyncio.Event(), asyncio.Event()
                read = lookup._read_fact_group

                async def pause(conn, repository, read_scope, group, *axes):
                    result = await read(conn, repository, read_scope, group, *axes)
                    if group == GROUPS[0] and not captured.is_set():
                        captured.set()
                        await asyncio.wait_for(release.wait(), 10)
                    return result

                async def wait_captured():
                    await asyncio.wait_for(captured.wait(), 10)

            monkeypatch.setattr(lookup, "_read_fact_group", pause)
            reading = asyncio.create_task(repo.read_fact_pair(scope, GROUPS, **coords))
            try:
                await wait_captured()
                if change == "erase":
                    await memory.forget(memory_ids=(acceptance.event_id,), erase=True)
                else:
                    revised = await memory.remember_fact(
                        ACCEPT, "2025-09-02", valid_from=instant(9, 2),
                        corrects_id=acceptance.claim_ids[0], idempotency_key="accept-v2",
                    )
            finally:
                release.set()
                captured_pair = await reading
            left, right = captured_pair
            check(left, "2025-08-15", correction)
            check(right, "2025-09-03", acceptance)
            # Do not reuse this captured pair as a delivery proof. A second read
            # at the identical coordinates must reflect the committed change.
            new_left, new_right = await repo.read_fact_pair(scope, GROUPS, **coords)
            check(new_left, "2025-08-15", correction)
            if change == "erase":
                assert not new_right.claims and new_right.source_quote is None
            else:
                check(new_right, "2025-09-02", revised)

    asyncio.run(run())
