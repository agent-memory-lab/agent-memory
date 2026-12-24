"""Native SQLite checks for opt-in research waves and final revalidation."""
import asyncio
from dataclasses import replace

import pytest

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_research import (
    EvidenceGap, EvidenceRequirement, EvidenceResearchLoop, EvidenceUse,
    QueryContract, ReaderAssessment, ResearchLimits, FinalizedEvidence, evidence_records,
)
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.packing import token_estimate


@pytest.mark.parametrize('erase_after_second_read', [False, True])
@pytest.mark.parametrize('guarded_host_reader', [False, True])
def test_budgeted_wave_real_native_and_final_guard(tmp_path, erase_after_second_read, guarded_host_reader):
    async def run():
        scope = MemoryScope('v8-budgeted-wave', session_id='one')
        async with AgentMemory.local(tmp_path / 'native.db', scope=scope) as memory:
            await memory.remember('Deployment briefing references violet.')
            second = await memory.remember('Violet specialist is Mei.')
            contract = QueryContract(
                MemoryQuery(scope, 'deployment', limit=4, token_budget=256,
                            include_current_state=False),
                (EvidenceRequirement('briefing', 'deployment briefing'),
                 EvidenceRequirement('owner', 'violet specialist')),
                limits=ResearchLimits(max_evidence_items=4),
            )
            backend = SQLiteResearchBackend.from_memory(memory)
            search = backend.search
            finalize = backend.finalize
            searches, guards, readers, checked_inputs = [], [], [], []

            async def observe_search(c, requirement, route, allowance):
                searches.append((c.query.token_budget, c.query.limit, c.fingerprint))
                return await search(c, requirement, route, allowance)

            async def observe_finalize(c, bundles, receipts, allowance):
                guards.append(c.fingerprint)
                checked = await finalize(c, bundles, receipts, allowance)
                checked_inputs.append(checked)
                return checked

            backend.search = observe_search
            backend.finalize = observe_finalize

            async def reader(c, records, allowance, *, finalized_evidence=None):
                readers.append(c.fingerprint)
                if guarded_host_reader:
                    assert type(finalized_evidence) is FinalizedEvidence
                    assert finalized_evidence is not checked_inputs[-1]
                    assert finalized_evidence == checked_inputs[-1]
                    assert evidence_records(finalized_evidence.bundles) == records
                    assert not finalized_evidence.valid_receipts
                else:
                    assert finalized_evidence is None
                supports, gaps = [], []
                for name, text in [('briefing','Deployment briefing'),('owner','Mei')]:
                    keys = tuple(r.key for r in records if text in r.text)
                    if keys:
                        supports.append(EvidenceUse(name, keys))
                    else:
                        gaps.append(EvidenceGap(name))
                if erase_after_second_read and not gaps:
                    await memory.forget(memory_ids=(second.event_id,), erase=True)
                return ReaderAssessment('Mei.' if not gaps else '', tuple(supports), tuple(gaps))

            if guarded_host_reader:
                with pytest.raises(ValueError, match='requires_zero_model'):
                    EvidenceResearchLoop(backend, reader, reader_accepts_finalized_evidence=True)
                with pytest.raises(ValueError, match='requires_input_guard'):
                    EvidenceResearchLoop(object(), reader, reader_model_calls=0,
                                         reader_accepts_finalized_evidence=True)
            result = await EvidenceResearchLoop(
                backend, reader, reserve_research_budget=True,
                reader_model_calls=0 if guarded_host_reader else 1,
                reader_accepts_finalized_evidence=guarded_host_reader,
            ).answer(contract)
            assert searches[0][:2] == (128, 2)
            assert len(searches) == 2, 'native fixture must exercise the second wave'
            assert all(fp == contract.fingerprint for fp in guards + readers)
            assert len(readers) == 2 and len(guards) == 3
            assert result.model_calls == 0
            if erase_after_second_read:
                assert result.status == 'partial'
                assert result.reason == 'evidence_changed_before_delivery'
                assert result.answer is None and result.evidence == ()
            else:
                assert result.status == 'answered' and result.answer == 'Mei.'
                assert len(result.evidence) <= 4
                assert sum(token_estimate(r.text) for r in result.evidence) <= 256
                assert result.entailment_verified is False
    asyncio.run(run())


@pytest.mark.parametrize("journal", [False, True])
@pytest.mark.parametrize("outcome", ["both", "one", "erased", "split", "transport"])
def test_followup_keeps_room_to_read_and_revalidate(tmp_path, journal, outcome):
    """One native result can fill two gaps. Another search would starve the reader."""
    async def run():
        scope = MemoryScope("v8-finalization", session_id="one")
        async with AgentMemory.local(tmp_path / "followup.db", scope=scope) as memory:
            await memory.remember("Deployment briefing references violet.")
            details = await memory.remember(
                "Violet specialist is Mei." if outcome in ("one", "split")
                else "Violet specialist is Mei in Oslo."
            )
            split = outcome == "split"
            if split:
                await memory.remember("Office city is Oslo.")
            limits = ResearchLimits(
                max_calls=7 + 3 * int(journal) + int(split),
                max_evidence_items=4,
                max_model_calls=0,
            )
            contract = QueryContract(
                MemoryQuery(scope, "deployment", limit=4, token_budget=256,
                            include_current_state=False),
                (EvidenceRequirement("owner", "violet specialist"),
                 EvidenceRequirement("city", "office city")),
                limits=limits,
            )
            backend = SQLiteResearchBackend.from_memory(memory)
            searches, reads, entries = [], [], []
            search = backend.search

            async def observe(c, requirement, route, allowance):
                searches.append(requirement.id if requirement else None)
                return await search(c, requirement, route, allowance)

            async def sink(entry):
                entries.append(entry.action)

            async def read(c, records, allowance):
                reads.append(c.fingerprint)
                uses, gaps = [], []
                for rid, term in (("owner", "Mei"), ("city", "Oslo")):
                    matches = tuple(r.key for r in records if term in r.text)
                    if matches:
                        uses.append(EvidenceUse(rid, matches))
                    else:
                        gaps.append(EvidenceGap(rid))
                if not gaps and outcome == "erased":
                    await memory.forget(memory_ids=(details.event_id,), erase=True)
                return ReaderAssessment("" if gaps else "Mei, Oslo", tuple(uses), tuple(gaps))

            backend.search = observe
            loop = EvidenceResearchLoop(
                backend, read, reserve_research_budget=True, reader_model_calls=0,
                decision_sink=sink if journal else None,
            )
            if outcome == "transport":
                # Measure a successful two-search run on the same inputs. One
                # extra call slot cannot justify spending the reader's bytes.
                read.input_overhead_bytes = 256
                baseline = await loop.answer(contract)
                assert baseline.status == "answered"
                contract = replace(contract, limits=replace(
                    limits, max_calls=limits.max_calls + 1,
                    max_reserved_tokens=baseline.reserved_tokens,
                ))
                searches.clear()
                reads.clear()
                entries.clear()
            result = await loop.answer(contract)
            assert searches == ([None, "owner", "city"] if split else [None, "owner"])
            assert reads == [contract.fingerprint] * 2
            assert result.calls <= contract.limits.max_calls
            assert result.model_call_reservations == 0
            deferred = any(
                e.stage == "wave_budget" and e.outcome == "reserved_for_validation"
                for e in result.events
            )
            assert deferred == (not split)
            if outcome in ("both", "split", "transport"):
                assert result.status == "answered" and result.answer == "Mei, Oslo"
                assert result.calls == limits.max_calls
                assert result.reserved_tokens <= contract.limits.max_reserved_tokens
                assert len(entries) == (3 if journal else 0)
            else:
                assert result.status == "partial" and result.answer is None and not result.evidence
                if outcome == "erased":
                    assert result.reason == "evidence_changed_before_delivery"
                else:
                    assert result.missing_requirements == ("city",)
                    assert result.reason == "call_budget_exhausted"

    asyncio.run(run())


@pytest.mark.parametrize("max_calls", [7, 8, 9])
def test_journal_too_tight_for_two_waves_keeps_full_initial_query(tmp_path, max_calls):
    """The first read can answer if both rows reach it. A second read cannot fit."""
    async def run():
        scope = MemoryScope("v8-journal-floor", session_id="one")
        async with AgentMemory.local(tmp_path / "native.db", scope=scope) as memory:
            await memory.remember("Cobalt owner is Mei.")
            await memory.remember("Cobalt office is Oslo.")
            limits = ResearchLimits(max_calls=max_calls, max_model_calls=0, max_evidence_items=2)
            contract = QueryContract(
                MemoryQuery(scope, "Cobalt", limit=2, token_budget=256, include_current_state=False),
                (EvidenceRequirement("owner", "Cobalt owner"),
                 EvidenceRequirement("office", "Cobalt office")), limits=limits,
            )
            backend = SQLiteResearchBackend.from_memory(memory)
            entries, inputs = [], []

            async def journal(event):
                entries.append(event.action)

            async def reader(c, records, allowance):
                inputs.append(len(records))
                uses = []
                for rid, needle in (("owner", "Mei"), ("office", "Oslo")):
                    keys = tuple(r.key for r in records if needle in r.text)
                    if keys:
                        uses.append(EvidenceUse(rid, keys))
                return ReaderAssessment("Mei in Oslo" if len(uses) == 2 else "", tuple(uses))

            result = await EvidenceResearchLoop(
                backend, reader, reserve_research_budget=True, reader_model_calls=0,
                decision_sink=journal,
            ).answer(contract)
            assert result.status == "answered", (result.reason, inputs)
            assert result.answer == "Mei in Oslo" and inputs == [2]
            assert result.calls == 6 and len(entries) == 2
            assert result.model_calls == 0 and result.model_call_reservations == 0

    asyncio.run(run())

@pytest.mark.parametrize(("route", "fallback", "allowed", "rounds", "max_calls", "recovered"), [
    ("native", False, ("native", "semantic"), 3, 24, True),
    ("semantic", False, ("native", "semantic"), 3, 24, False),
    ("semantic", True, ("native", "semantic"), 3, 24, True),
    ("semantic", True, ("semantic",), 3, 24, False),
    ("semantic", True, ("native", "semantic"), 2, 24, False),
    ("semantic", True, ("native", "semantic"), 3, 7, False),
])
def test_open_research_actual_unavailable_route_does_not_invent_evidence(
    tmp_path, route, fallback, allowed, rounds, max_calls, recovered,
):
    """Use the native backend's real partial_reason, not a fabricated batch."""
    async def run():
        scope = MemoryScope("v8-partial-route", session_id="one")
        async with AgentMemory.local(tmp_path / "native.db", scope=scope) as memory:
            await memory.remember("Deployment briefing references violet.")
            await memory.remember("Violet specialist is Mei.")
            contract = QueryContract(
                MemoryQuery(scope, "deployment", limit=4, token_budget=256,
                            include_current_state=False),
                (EvidenceRequirement("owner", "violet specialist",
                                     allowed_routes=allowed),),
                limits=ResearchLimits(max_rounds=rounds, max_calls=max_calls, max_model_calls=0,
                                      max_evidence_items=4),
            )
            backend = SQLiteResearchBackend.from_memory(memory)
            search = backend.search
            routes, reasons = [], []

            async def observe(c, requirement, selected, allowance):
                result = await search(c, requirement, selected, allowance)
                routes.append(selected)
                reasons.append(result.partial_reason)
                return result

            async def read(c, records, allowance):
                keys = tuple(r.key for r in records if "Mei" in r.text)
                if keys:
                    return ReaderAssessment("Mei", (EvidenceUse("owner", keys),))
                return ReaderAssessment(gaps=(EvidenceGap("owner", route),))

            backend.search = observe
            result = await EvidenceResearchLoop(
                backend, read, reader_model_calls=0, reserve_research_budget=True,
                allow_unavailable_route_fallback=fallback,
            ).answer(contract)
            switched = route == "semantic" and recovered
            assert routes == ["native", route] + (["native"] if switched else [])
            assert result.model_calls == 0
            assert result.calls <= contract.limits.max_calls
            assert result.reserved_tokens <= contract.limits.max_reserved_tokens
            assert any(e.stage == "route_fallback" for e in result.events) == switched
            if route == "native":
                assert reasons == [None, None]
            else:
                assert reasons == [None, "semantic_backend_unavailable"] + ([None] if switched else [])
                assert any(e.stage == "retrieve_semantic"
                           and e.outcome == "semantic_backend_unavailable" for e in result.events)
            if recovered:
                assert result.status == "answered" and result.answer == "Mei"
            else:
                assert result.status == "partial" and result.reason == "no_new_evidence"
                assert result.answer is None and not result.evidence
                assert result.missing_requirements == ("owner",)
    asyncio.run(run())

@pytest.mark.parametrize("mode", ["split", "shared", "mixed", "forbidden", "round_cap", "erased"])
def test_open_research_multiple_unavailable_fact_gaps(tmp_path, mode):
    """Actual native partial_reason; reassess after each authorized fallback."""
    async def run():
        scope = MemoryScope("v8-multi-fact-route", session_id="one")
        async with AgentMemory.local(tmp_path / "multi.db", scope=scope) as memory:
            await memory.remember("Deployment briefing references violet.")
            owner = await memory.remember(
                "Violet specialist is Mei in Oslo." if mode == "shared"
                else "Violet specialist is Mei."
            )
            if mode != "shared":
                await memory.remember("Office city is Oslo.")
            city_routes = ("semantic",) if mode == "forbidden" else ("native", "semantic")
            contract = QueryContract(
                MemoryQuery(scope, "deployment", limit=4, token_budget=256,
                            include_current_state=False),
                (EvidenceRequirement("owner", "violet specialist",
                                     allowed_routes=("native", "semantic")),
                 EvidenceRequirement("city", "office city", allowed_routes=city_routes)),
                limits=ResearchLimits(max_rounds=3 if mode == "round_cap" else 4,
                                      max_calls=24, max_model_calls=0, max_evidence_items=4),
            )
            backend = SQLiteResearchBackend.from_memory(memory)
            search = backend.search
            routes = []

            async def observe(c, requirement, route, allowance):
                result = await search(c, requirement, route, allowance)
                routes.append((requirement.id if requirement else None, route))
                if route == "semantic":
                    assert result.partial_reason == "semantic_backend_unavailable"
                return result

            async def read(c, records, allowance):
                uses, gaps = [], []
                for rid, term in (("owner", "Mei"), ("city", "Oslo")):
                    keys = tuple(r.key for r in records if term in r.text)
                    if keys:
                        uses.append(EvidenceUse(rid, keys))
                    else:
                        gaps.append(EvidenceGap(
                            rid, "native" if mode == "mixed" and rid == "city" else "semantic"
                        ))
                if not gaps and mode == "erased":
                    await memory.forget(memory_ids=(owner.event_id,), erase=True)
                return ReaderAssessment("Mei, Oslo" if not gaps else "", tuple(uses), tuple(gaps))

            backend.search = observe
            result = await EvidenceResearchLoop(
                backend, read, reader_model_calls=0, reserve_research_budget=True,
                allow_unavailable_route_fallback=True,
            ).answer(contract)
            expected = [(None, "native"), ("owner", "semantic"),
                        ("city", "native" if mode == "mixed" else "semantic"),
                        ("owner", "native")]
            if mode in ("split", "erased"):
                expected.append(("city", "native"))
            assert routes == expected
            assert len(routes) == len(set(routes))
            assert result.calls <= contract.limits.max_calls
            assert result.reserved_tokens <= contract.limits.max_reserved_tokens
            assert result.model_call_reservations == 0
            assert sum(e.stage == "route_fallback" for e in result.events) == (
                2 if mode in ("split", "erased") else 1
            )
            if mode in ("split", "shared", "mixed"):
                assert result.status == "answered" and result.answer == "Mei, Oslo"
            else:
                assert result.status == "partial" and result.answer is None and not result.evidence
                if mode == "erased":
                    assert result.reason == "evidence_changed_before_delivery"
                else:
                    assert result.missing_requirements == ("city",)
    asyncio.run(run())
