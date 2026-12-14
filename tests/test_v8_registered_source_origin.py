"""A registered point value is not necessarily a native registered source."""
import asyncio

import pytest
import test_atom_admission as base
from test_registered_fact_lookup import configured
from test_v8_native_fact_pair import GROUPS, check
from test_v8_registered_date_binding import ACCEPT, SWITCH, instant, seed

from agent_memory import AgentMemory
from agent_memory.retrieval.fact_lookup import FACT_EVENT

store = base.store


def test_native_registered_source_binds_exact_revision(store):
    async def run():
        async with store() as (engine, _, scope, clock):
            repo = engine.repository
            memory, original, acceptance, correction = await seed(repo, scope, clock)
            for known, value, receipt in (
                (instant(10), "2025-09-01", original),
                (instant(12), "2025-08-15", correction),
            ):
                axes = dict(valid_at=instant(9, 3), known_at=known)
                a, b = await repo.read_fact_pair(scope, GROUPS, **axes)
                check(a, value, receipt)
                check(b, "2025-09-03", acceptance)
                assert a.registered_source and b.registered_source
            await memory.forget(memory_ids=(correction.event_id,), erase=True)
            a, b = await repo.read_fact_pair(scope, GROUPS, **axes)
            assert not a.registered_source and not a.claims and b.registered_source

    asyncio.run(run())


def test_literal_legacy_date_cannot_be_certified_as_registered_source(store):
    async def run():
        async with store() as (engine, _, scope, clock):
            repo = engine.repository
            memory = await AgentMemory(
                configured(repo, {SWITCH: GROUPS[0], ACCEPT: GROUPS[1]},
                           require_delivery_guard=True), scope
            ).initialize()
            clock[0] = instant(9)
            # A generic ingestion supplies an exact literal, but cannot prove
            # that it is the native observation for the host's registered field.
            receipt = await memory.remember(
                "2025-09-01", claims=({
                    "key": GROUPS[0].claim_key, "value": "2025-09-01",
                    "text": "2025-09-01", "valid_from": instant(9).isoformat(),
                },), idempotency_key="generic-literal",
            )
            clock[0] = instant(9, 3)
            accept = await memory.remember_fact(
                ACCEPT, "2025-09-03", valid_from=instant(9, 3),
                idempotency_key="accept-native",
            )
            clock[0] = instant(10)
            axes = dict(valid_at=instant(9, 3), known_at=instant(10))
            ordinary = await memory.recall_fact(SWITCH, **axes)
            assert ordinary.status == "supported" and ordinary.value == "2025-09-01"
            a, b = await repo.read_fact_pair(scope, GROUPS, **axes)
            check(a, "2025-09-01", receipt)
            check(b, "2025-09-03", accept)
            assert not a.registered_source and b.registered_source
            # Public generic ingest may not impersonate a registered write.
            with pytest.raises(ValueError, match="registered facts require remember_fact"):
                await memory.remember("2025-09-01", event_type=FACT_EVENT)

    asyncio.run(run())
