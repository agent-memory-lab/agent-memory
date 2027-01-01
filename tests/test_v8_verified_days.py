"""Host recomputation of proposed calendar answers before native delivery."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_proof import ProvenResearchResult
from agent_memory.retrieval.evidence_research import EvidenceResearchLoop
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.evidence_research_contracts import (
    EvidenceUse,
    ReaderAssessment,
    ResearchLimits,
    TemporalResolution,
    digest,
)
from agent_memory.retrieval.requirement_graph import EvidenceRequirementGraph
from agent_memory.retrieval.temporal_join import (
    DateWitness,
    DayJoinResolver,
    EventDateOperand,
    compile_day_join,
)


class VerifiedDayTests(IsolatedAsyncioTestCase):
    async def _propose(self, *, start="2025-08-15", days=19, swap=False,
                       calls=10, missing=False, different_contract=False):
        home = Path(self.enterContext(TemporaryDirectory()))
        scope = MemoryScope("calendar", session_id="verification")
        memory = await self.enterAsyncContext(AgentMemory.local(home / "days.db", scope=scope))
        end = "2025-09-03"
        first = await memory.remember(f"Orion switch occurred on {start}.")
        second = await memory.remember(f"Orion acceptance occurred on {end}.")
        query = MemoryQuery(scope, "Orion switch acceptance", include_current_state=False)
        plan = compile_day_join(
            query, EventDateOperand("orion", "switch", "orion switch"),
            EventDateOperand("orion", "acceptance", "orion acceptance"),
            limits=ResearchLimits(max_model_calls=0, max_calls=calls),
        )
        left, right = (rid for rid, _ in plan.operands)
        relation = plan.relation_id
        graph = EvidenceRequirementGraph.for_contract(
            plan.contract, ((relation, (left, right)),)
        )

        def keys(records):
            by_id = {r.source_id: r.key for r in records}
            return by_id[first.event_id], by_id[second.event_id]

        async def reader(contract, records, allowance):
            a, b = keys(records)
            if swap:
                a, b = b, a
            return ReaderAssessment("", (
                EvidenceUse(left, (a,)), EvidenceUse(right, (b,)),
                EvidenceUse(relation, (a, b)),
            ))

        async def propose(contract, records, allowance):
            a, b = keys(records)
            value = f"{days} calendar days ({start} to {end})"
            return (TemporalResolution(relation, value, "day", False, (b, a)),)

        def host_witnesses(bound, records):
            by_id = {r.source_id: r for r in records}
            expected = [(left, first.event_id, start), (right, second.event_id, end)]
            if missing:
                expected.pop()
            return tuple(
                DateWitness.bind(bound, rid, by_id[source], day=day,
                                 offset=by_id[source].text.index(day))
                for rid, source, day in expected
            )

        check = plan
        if different_contract:
            check = replace(plan, contract=replace(plan.contract, actor="another host"))
        loop = EvidenceResearchLoop(
            SQLiteResearchBackend.from_memory(memory), reader,
            temporal_resolver=propose, reader_model_calls=0, requirement_graph=graph,
            proof_context_sha256=digest(("calendar", "verified")),
            day_join_verifier=DayJoinResolver(check, host_witnesses),
        )
        return await loop.answer(plan.contract)

    async def test_separate_calendar_inputs_accept_both_orion_intervals(self):
        for start, days in (("2025-09-01", 2), ("2025-08-15", 19)):
            result = await self._propose(start=start, days=days, calls=6)
            self.assertIs(type(result), ProvenResearchResult)
            self.assertEqual((result.status, result.calls, result.model_calls), ("answered", 6, 0))
            self.assertIn(f"{days} calendar days ({start} to 2025-09-03)", result.answer)
            self.assertEqual(result.events[-2].stage, "final_guard")

    async def test_invalid_proposals_cannot_issue_proofs(self):
        for case in ({"swap": True}, {"days": 999}, {"missing": True}):
            with self.subTest(case=case):
                result = await self._propose(**case)
                self.assertEqual(result.reason, "day_join_verification_failed")
                self.assertEqual((result.status, result.answer, result.evidence), ("partial", None, ()))
                self.assertFalse(hasattr(result, "proof"))
                self.assertFalse(any(e.stage == "delivery_candidate" for e in result.events))

    async def test_verification_cannot_spend_the_final_guard_slot(self):
        result = await self._propose(calls=5)
        self.assertEqual(result.reason, "call_budget_exhausted")
        self.assertEqual((result.calls, result.answer, result.evidence), (4, None, ()))

    async def test_mismatched_host_contract_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "day_join_verifier_contract_mismatch"):
            await self._propose(different_contract=True)
