"""Native date-source controls for the next V8-15 historical research batch.

Keep registered fact controls separate from the currently unsupported generic
historical research route. No model, external data or benchmark labels.
"""
import asyncio
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock

import pytest
import test_atom_admission as base
from test_registered_fact_lookup import configured

from agent_memory import AgentMemory
from agent_memory.domain import Citation, MemoryQuery, ScopeLevel
from agent_memory.retrieval.evidence_research import EvidenceResearchLoop, evidence_records
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.fact_lookup import FactGroup
from agent_memory.retrieval.temporal_join import EventDateOperand, compile_day_join

store = base.store
SWITCH = "Orion switch date"
ACCEPT = "Orion acceptance date"
EVENT_FIELDS = {
    ("orion", "switch"): "orion.switch.date",
    ("orion", "acceptance"): "orion.acceptance.date",
}


def instant(month, day=1):
    return datetime(2025, month, day, tzinfo=UTC)


async def seed(repo, scope, clock):
    groups = {
        SWITCH: FactGroup(ScopeLevel.SESSION, claim_key="orion.switch.date"),
        ACCEPT: FactGroup(ScopeLevel.SESSION, claim_key="orion.acceptance.date"),
    }
    memory = await AgentMemory(
        configured(repo, groups, require_delivery_guard=True,
                   fact_event_fields=EVENT_FIELDS), scope,
    ).initialize()
    clock[0] = instant(9)
    original = await memory.remember_fact(
        SWITCH, "2025-09-01", valid_from=instant(9), idempotency_key="switch-v1",
    )
    clock[0] = instant(9, 3)
    acceptance = await memory.remember_fact(
        ACCEPT, "2025-09-03", valid_from=instant(9, 3), idempotency_key="accept-v1",
    )
    clock[0] = instant(11)
    correction = await memory.remember_fact(
        SWITCH, "2025-08-15", valid_from=instant(8, 15),
        corrects_id=original.claim_ids[0], idempotency_key="switch-v2",
    )
    clock[0] = instant(12)
    return memory, original, acceptance, correction


async def checked_fact(memory, question, known, expected, receipt):
    coordinates = dict(valid_at=instant(9, 3), known_at=known)
    answer = await memory.recall_fact(question, **coordinates)
    assert (answer.status, answer.value, answer.citations) == (
        "supported", expected, (Citation(receipt.claim_ids[0], (receipt.event_id,)),),
    )
    bundle = await memory.recall(question, **coordinates)
    lookup = bundle.retrieval_metadata["fact_lookup"]
    assert lookup["status"] == "supported"
    assert lookup["source_quote"]["source_event_id"] == receipt.event_id
    assert lookup["source_quote"]["value_binding"] == "literal_value"
    records = evidence_records((bundle,))
    assert len(records) == 1 and records[0].source_id == receipt.claim_ids[0]
    assert expected in records[0].text
    return answer.value, records[0].key


def test_registered_date_sources_before_and_after_correction(store):
    """Two real stores must agree on exact source version, not just the interval."""
    async def run():
        async with store() as (engine, _, scope, clock):
            memory, original, acceptance, correction = await seed(
                engine.repository, scope, clock,
            )
            keys = []
            for known, switch, receipt, elapsed in (
                (instant(10), "2025-09-01", original, 2),
                (instant(12), "2025-08-15", correction, 19),
            ):
                start, key = await checked_fact(memory, SWITCH, known, switch, receipt)
                end, _ = await checked_fact(memory, ACCEPT, known, "2025-09-03", acceptance)
                assert (date.fromisoformat(end) - date.fromisoformat(start)).days == elapsed
                keys.append(key)
            assert keys[0] != keys[1]

            await memory.forget(memory_ids=(correction.event_id,), erase=True)
            missing = await memory.recall_fact(
                SWITCH, valid_at=instant(9, 3), known_at=instant(12),
            )
            assert (missing.status, missing.value, missing.citations) == ("unknown", None, ())
            await checked_fact(memory, SWITCH, instant(10), "2025-09-01", original)
            await checked_fact(memory, ACCEPT, instant(12), "2025-09-03", acceptance)

    asyncio.run(run())


@pytest.mark.parametrize("store", ["sqlite"], indirect=True)
def test_default_historical_research_refuses_even_with_valid_registered_sources(store):
    """Baseline limitation: do not change the default raw-event research route."""
    async def run():
        async with store() as (engine, _, scope, clock):
            memory, original, acceptance, correction = await seed(
                engine.repository, scope, clock,
            )
            reader = AsyncMock()
            backend = SQLiteResearchBackend.from_memory(memory)
            loop = EvidenceResearchLoop(backend, reader, reader_model_calls=0)
            for known, switch, receipt in (
                (instant(10), "2025-09-01", original),
                (instant(12), "2025-08-15", correction),
            ):
                await checked_fact(memory, SWITCH, known, switch, receipt)
                await checked_fact(memory, ACCEPT, known, "2025-09-03", acceptance)
                plan = compile_day_join(
                    MemoryQuery(scope, "Calendar days from Orion switch to acceptance",
                                valid_at=instant(9, 3), known_at=known,
                                limit=2, token_budget=2048),
                    EventDateOperand("orion", "switch", SWITCH),
                    EventDateOperand("orion", "acceptance", ACCEPT),
                )
                result = await loop.answer(plan.contract)
                assert (result.status, result.reason, result.calls) == (
                    "partial", "historical_research_unsupported", 0,
                )
                assert result.answer is None and result.evidence == ()
                assert not hasattr(result, "proof")
            reader.assert_not_awaited()

    asyncio.run(run())


def test_unbound_date_is_not_a_supported_registered_fact(store):
    """An unrelated date appearing in the source is not a bound field value."""
    async def run():
        async with store() as (engine, _, scope, clock):
            memory = await AgentMemory(
                configured(engine.repository, {
                    SWITCH: FactGroup(ScopeLevel.SESSION, claim_key="orion.switch.date"),
                }, require_delivery_guard=True), scope,
            ).initialize()
            clock[0] = instant(9)
            quote = "Orion switch 2025-09-01; rehearsal 2025-08-15."
            await memory.remember(
                quote, claims=({
                    "key": "orion.switch.date", "value": "2025-08-15", "text": quote,
                    "valid_from": instant(9).isoformat(),
                },), idempotency_key="unbound-date",
            )
            clock[0] = instant(10)
            axes = dict(valid_at=instant(9, 3), known_at=instant(10))
            answer = await memory.recall_fact(SWITCH, **axes)
            assert (answer.status, answer.reason, answer.value, answer.citations) == (
                "partial", "source_value_unverified", None, (),
            )
            bundle = await memory.recall(SWITCH, **axes)
            assert bundle.retrieval_metadata["fact_lookup"]["status"] == "partial"

    asyncio.run(run())
