"""Native SQLite delivery checks for plain fact queries, without a proof graph."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_research import (
    EvidenceGap,
    EvidenceRequirement,
    EvidenceResearchLoop,
    EvidenceUse,
    QueryContract,
    ReaderAssessment,
)
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend


class DeliveryInputTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        scope = MemoryScope("delivery-inputs", session_id="one")
        self.memory = await self.enterAsyncContext(
            AgentMemory.local(home / "memory.db", scope=scope)
        )
        self.backend = SQLiteResearchBackend.from_memory(self.memory)
        self.owner = (await self.memory.remember("Violet briefing owner is Mei.")).event_id
        self.tag = (await self.memory.remember("Violet briefing tag is ORCHID.")).event_id
        self.office = (await self.memory.remember("Violet office is North.")).event_id
        self.all_ids = {self.owner, self.tag, self.office}

    async def _answer(self, *, erase=None, overlap=False, followup=False):
        query = MemoryQuery(
            self.memory.scope,
            "briefing" if followup else "violet",
            limit=4,
            token_budget=256,
            include_current_state=False,
        )
        contract = QueryContract(
            query,
            (
                EvidenceRequirement("owner", "briefing owner"),
                EvidenceRequirement("office", "office"),
            ),
        )
        inputs, erasures = [], []

        async def reader(contract, records, allowance):
            by_id = {r.source_id: r for r in records}
            inputs.append(set(by_id))
            owner = by_id[self.owner]
            support = (EvidenceUse("owner", (owner.key,)),)
            if self.office not in by_id:
                return ReaderAssessment("", support, (EvidenceGap("office"),))
            office = by_id[self.office]
            support += (EvidenceUse("office", (office.key,)),)
            # Even uncited input can influence the reader's free-form answer.
            answer = " ".join((owner.text, office.text, by_id[self.tag].text))
            if erase is not None:
                erasures.append(await self.memory.forget(memory_ids=(erase,), erase=True))
            gaps = (EvidenceGap("owner"),) if overlap else ()
            return ReaderAssessment(answer, support, gaps)

        result = await EvidenceResearchLoop(self.backend, reader).answer(contract)
        # Callback errors become partial results, so verify the fixture here.
        expected = [{self.owner, self.tag}, self.all_ids] if followup else [self.all_ids]
        self.assertEqual(inputs, expected)
        if erase is not None:
            self.assertEqual([e.affected_events for e in erasures], [1])
        self.assertEqual(result.model_calls, 0)
        return result

    def _assert_withheld(self, result):
        self.assertEqual(result.status, "partial")
        self.assertIsNone(result.answer)
        self.assertEqual(result.evidence, ())
        self.assertEqual(result.coverage_receipts, ())
        self.assertFalse(any(e.stage == "delivery" for e in result.events))

    async def test_unchanged_inputs_allow_delivery(self):
        result = await self._answer()
        self.assertEqual(result.status, "answered")
        self.assertIn("ORCHID", result.answer)
        self.assertEqual({r.source_id for r in result.evidence}, self.all_ids)
        self.assertFalse(result.entailment_verified)

    async def test_disjoint_support_and_gap_allow_followup(self):
        result = await self._answer(followup=True)
        self.assertEqual(result.status, "answered")
        self.assertIn("ORCHID", result.answer)
        self.assertIn("North", result.answer)

    async def test_erased_citation_keeps_original_reason(self):
        result = await self._answer(erase=self.owner)
        self._assert_withheld(result)
        self.assertEqual(result.reason, "evidence_changed_before_delivery")

    async def test_erased_uncited_input_blocks_delivery(self):
        result = await self._answer(erase=self.tag)
        self._assert_withheld(result)
        self.assertEqual(result.reason, "processing_evidence_changed_before_delivery")

    async def test_followup_preserves_uncited_input_dependency(self):
        result = await self._answer(erase=self.tag, followup=True)
        self._assert_withheld(result)
        self.assertEqual(result.reason, "processing_evidence_changed_before_delivery")

    async def test_support_and_gap_for_same_requirement_block_delivery(self):
        result = await self._answer(overlap=True)
        self._assert_withheld(result)
        self.assertEqual(result.reason, "contradictory_reader_assessment")
