"""Native historical day joins, including real writes at both guard boundaries."""
import asyncio
from dataclasses import replace

import pytest
import test_atom_admission as base
from test_registered_fact_lookup import configured
from test_v8_native_fact_pair import GROUPS
from test_v8_registered_date_binding import ACCEPT, SWITCH, instant, seed

from agent_memory import AgentMemory
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_proof import ProvenResearchResult, validate_proven_result
from agent_memory.retrieval.evidence_research_contracts import (
    EvidenceUse, ReaderAssessment, ResearchLimits,
)
from agent_memory.retrieval.registered_day_join import (
    _RegisteredDayJoinBackend, research_registered_days,
)
from agent_memory.retrieval.temporal_join import EventDateOperand, compile_day_join

store = base.store


def plan(scope, known, *, limit=2, calls=24, items=2, first=SWITCH, second=ACCEPT):
    return compile_day_join(
        MemoryQuery(scope, "Calendar days from Orion switch to acceptance",
                    valid_at=instant(9, 3), known_at=known, limit=limit, token_budget=512),
        EventDateOperand("orion", "switch", first),
        EventDateOperand("orion", "acceptance", second),
        limits=ResearchLimits(max_model_calls=0, max_calls=calls, max_evidence_items=items),
    )


def denied(result, reason):
    assert (result.status, result.reason, result.answer, result.evidence) == (
        "partial", reason, None, (),
    )
    assert not hasattr(result, "proof")
    assert result.model_calls == result.model_call_reservations == 0


def test_registered_history_uses_original_source_and_revision_in_real_proof(store):
    async def run():
        async with store() as (engine, _, scope, clock):
            memory, original, acceptance, correction = await seed(engine.repository, scope, clock)
            results = []
            for known, receipt, days in ((instant(10), original, 2), (instant(12), correction, 19)):
                p = plan(scope, known)
                result = await research_registered_days(memory, p)
                assert type(result) is ProvenResearchResult
                validate_proven_result(result)
                assert result.calls == 6 and result.model_calls == 0
                assert f"{days} calendar days" in result.answer
                assert [r.source_id for r in result.evidence] == [receipt.event_id, acceptance.event_id]
                assert all(r.source_revision and len(r.source_revision) == 64 for r in result.evidence)
                assert result.proof.content.contract_fingerprint == p.contract.fingerprint
                assert result.proof.validation.reusable_without_reexecution is False
                results.append(result)
            assert results[0].evidence[0].source_revision != results[1].evidence[0].source_revision
            assert results[0].evidence[1] == results[1].evidence[1]
            await memory.forget(memory_ids=(correction.event_id,), erase=True)
            denied(await research_registered_days(memory, plan(scope, instant(12))),
                   "no_authorized_assertion")
            assert (await research_registered_days(memory, plan(scope, instant(10)))).status == "answered"

    asyncio.run(run())


@pytest.mark.parametrize("change,stage,reason", [
    ("erase", "research_evidence", "evidence_changed_before_reader"),
    ("erase", "research_delivery_candidate", "evidence_changed_before_delivery"),
    ("correction", "research_delivery_candidate", "evidence_changed_before_delivery"),
])
def test_whole_native_pair_rechecked_at_input_and_final_delivery(store, change, stage, reason):
    async def run():
        async with store() as (engine, _, scope, clock):
            memory, _, acceptance, _ = await seed(engine.repository, scope, clock)
            seen = []

            async def sink(record):
                if record.action != stage:
                    return
                seen.append(record.action)
                if change == "erase":
                    await memory.forget(memory_ids=(acceptance.event_id,), erase=True)
                else:
                    await memory.remember_fact(
                        ACCEPT, "2025-09-02", valid_from=instant(9, 2),
                        corrects_id=acceptance.claim_ids[0], idempotency_key="accept-revised",
                    )

            result = await research_registered_days(memory, plan(scope, instant(12)), decision_sink=sink)
            denied(result, reason)
            assert seen == [stage]
            if stage == "research_evidence":
                assert not any(e.stage == "reader" for e in result.events)

    asyncio.run(run())


def test_future_correction_does_not_change_fixed_past_pair(store):
    async def run():
        async with store() as (engine, _, scope, clock):
            memory, original, acceptance, _ = await seed(engine.repository, scope, clock)

            async def sink(record):
                if record.action == "research_delivery_candidate":
                    await memory.remember_fact(
                        ACCEPT, "2025-09-02", valid_from=instant(9, 2),
                        corrects_id=acceptance.claim_ids[0], idempotency_key="future-accept",
                    )

            result = await research_registered_days(memory, plan(scope, instant(10)), decision_sink=sink)
            assert type(result) is ProvenResearchResult
            validate_proven_result(result)
            assert "2 calendar days" in result.answer
            assert [r.source_id for r in result.evidence] == [original.event_id, acceptance.event_id]

    asyncio.run(run())


@pytest.mark.parametrize("kind,reason", [
    ("legacy", "registered_day_source_unverified"),
    ("invalid", "registered_day_value_invalid"),
    ("missing", "no_authorized_assertion"),
])
def test_partial_or_unattested_pair_is_never_reader_input(store, kind, reason):
    async def run():
        async with store() as (engine, _, scope, clock):
            memory = await AgentMemory(
                configured(engine.repository, {SWITCH: GROUPS[0], ACCEPT: GROUPS[1]},
                           require_delivery_guard=True), scope,
            ).initialize()
            clock[0] = instant(9)
            if kind == "legacy":
                await memory.remember("2025-09-01", claims=({
                    "key": GROUPS[0].claim_key, "value": "2025-09-01", "text": "2025-09-01",
                    "valid_from": instant(9).isoformat(),
                },), idempotency_key="legacy")
            elif kind == "invalid":
                await memory.remember_fact(SWITCH, "not-a-date", valid_from=instant(9),
                                           idempotency_key="invalid")
            clock[0] = instant(9, 3)
            await memory.remember_fact(ACCEPT, "2025-09-03", valid_from=instant(9, 3),
                                       idempotency_key="accept")
            clock[0] = instant(10)
            result = await research_registered_days(memory, plan(scope, instant(10)))
            denied(result, reason)
            assert not any(e.stage == "reader" for e in result.events)

    asyncio.run(run())


def test_pair_does_not_bypass_budgets_or_swap_operands(store, monkeypatch):
    async def run():
        async with store() as (engine, _, scope, clock):
            memory, _, _, _ = await seed(engine.repository, scope, clock)
            for options in ({"limit": 1}, {"items": 1}):
                denied(await research_registered_days(memory, plan(scope, instant(12), **options)),
                       "registered_day_budget_insufficient")
            denied(await research_registered_days(memory, plan(scope, instant(12), calls=5)),
                   "call_budget_exhausted")
            with pytest.raises(ValueError, match="explicit_local_historical_day_join_required"):
                await research_registered_days(memory, plan(replace(scope, session_id="other"), instant(12)))
            with pytest.raises(ValueError, match="two_distinct_local_plain_fact_groups_required"):
                await research_registered_days(memory, plan(scope, instant(12), first="unregistered"))

            async def swapped(self, contract, records, allowance):
                left, right = (rid for rid, _ in self.plan.operands)
                a, b = (r.key for r in records)
                return ReaderAssessment(supports=(
                    EvidenceUse(left, (b,)), EvidenceUse(right, (a,)),
                    EvidenceUse(self.plan.relation_id, (a, b)),
                ))

            monkeypatch.setattr(_RegisteredDayJoinBackend, "reader", swapped)
            denied(await research_registered_days(memory, plan(scope, instant(12))),
                   "day_join_verification_failed")

    asyncio.run(run())
