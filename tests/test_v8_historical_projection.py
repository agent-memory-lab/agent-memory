"""Cutoff checks at ranking, reader measurement and final native delivery."""

from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryQuery, ScopeLevel
from agent_memory.retrieval.fact_lookup import FactGroup
from agent_memory.retrieval.lossless_packing import LosslessBudget

TARGET = datetime(2025, 8, 20, tzinfo=UTC)
CUTOFF = datetime(2025, 10, 1, tzinfo=UTC)
PUBLICATION = datetime(2025, 11, 1, tzinfo=UTC)
SCHEDULED_END = datetime(2025, 12, 31, tzinfo=UTC)
QUESTION = "Which pool serves Orion?"


class ProjectionTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        self.ranked = []
        self.measured = []
        self.final = []
        self.during_ranking = None
        self.memory = await self.enterAsyncContext(AgentMemory.local(
            home / "history.db",
            scope=MemoryScope("orion", session_id="one"),
            fact_questions={
                QUESTION: FactGroup(ScopeLevel.SESSION, claim_key="orion.pool"),
            },
            reranker=self,
            lossless_packing_budget=LosslessBudget(self.measure, "fixture", self.count_bundle),
            require_delivery_guard=True,
        ))
        self.original = await self.observe("Pool A", datetime(2025, 7, 1, tzinfo=UTC))

    async def observe(self, text, publication, corrects=None):
        start = publication if corrects is None else datetime(2025, 8, 15, tzinfo=UTC)
        claim = {
            "key": "orion.pool", "text": text, "value": text,
            "valid_from": start.isoformat(), "valid_to": SCHEDULED_END.isoformat(),
            "corrects_id": corrects,
        }
        with (
            patch("agent_memory.kernel.utc_now", return_value=publication),
            patch("agent_memory.retrieval.temporal_history.utc_now", return_value=publication),
        ):
            return await self.memory.remember(text, claims=(claim,))

    async def correct(self):
        return await self.observe("Pool B", PUBLICATION, self.original.claim_ids[0])

    async def rerank(self, query, candidates):
        self.ranked.extend((v.text, v.metadata["system_to"]) for v in candidates)
        if self.during_ranking is not None:
            await self.during_ranking()
        return candidates

    def measure(self, state, items):
        self.measured.extend((c.text, c.system_to) for c in state)
        self.measured.extend((i.text, i.metadata["system_to"]) for i in items)
        return len(state) + len(items)

    def count_bundle(self, bundle):
        self.final.extend((c.text, c.system_to) for c in bundle.current_state)
        self.final.extend((i.text, i.metadata["system_to"]) for i in bundle.relevant_memories)
        return len(bundle.current_state) + len(bundle.relevant_memories)

    def assert_projected(self, bundle):
        self.assertEqual(len(bundle.current_state), 1)
        claim = bundle.current_state[0]
        self.assertEqual(claim.provenance.source_event_ids, (self.original.event_id,))
        self.assertIsNone(claim.system_to)
        self.assertEqual(claim.valid_to, SCHEDULED_END)
        self.assertEqual(set(self.measured), {("Pool A", None)})
        self.assertEqual(set(self.final), {("Pool A", None)})

    async def test_identical_cutoff_before_and_after_late_correction(self):
        before = await self.memory.recall("Orion pool", valid_at=TARGET, known_at=CUTOFF)
        await self.correct()
        after = await self.memory.recall("Orion pool", valid_at=TARGET, known_at=CUTOFF)
        self.assertEqual(self.ranked, [("Pool A", None)] * 2)
        self.assertEqual(before.current_state, after.current_state)
        self.assert_projected(after)
        # The underlying bitemporal audit read still has both interval endpoints.
        audit = await self.memory.provider.get_state_at(
            self.memory.scope, valid_at=TARGET, known_at=CUTOFF,
        )
        self.assertEqual(audit[0].system_to, PUBLICATION)

    async def test_registered_fact_projects_before_both_reader_counters(self):
        await self.correct()
        result = await self.memory.recall(QUESTION, valid_at=TARGET, known_at=CUTOFF)
        self.assertEqual(result.retrieval_metadata["fact_lookup"]["status"], "supported")
        self.assertEqual(self.ranked, [])
        self.assert_projected(result)

    async def test_history_item_metadata_does_not_reveal_future_boundary(self):
        await self.correct()
        query = MemoryQuery(
            self.memory.scope, "Orion pool", valid_at=TARGET, known_at=CUTOFF,
            include_current_state=False,
        )
        bundle = await self.memory.provider.retrieve(query)
        self.assertEqual(len(bundle.relevant_memories), 1)
        item = bundle.relevant_memories[0]
        self.assertEqual(item.metadata["valid_to"], SCHEDULED_END.isoformat())
        self.assertIsNone(item.metadata["system_to"])
        self.assertEqual(self.ranked, [("Pool A", None)])
        self.assertEqual(set(self.measured), {("Pool A", None)})
        self.assertEqual(set(self.final), {("Pool A", None)})

    async def test_late_write_between_ranking_and_final_guard(self):
        self.during_ranking = self.correct
        bundle = await self.memory.recall("Orion pool", valid_at=TARGET, known_at=CUTOFF)
        self.assertEqual(self.ranked, [("Pool A", None)])
        self.assert_projected(bundle)

    async def test_correction_is_visible_exactly_at_publication(self):
        correction = await self.correct()
        answer = await self.memory.recall_fact(QUESTION, valid_at=TARGET, known_at=PUBLICATION)
        self.assertEqual(answer.value, "Pool B")
        self.assertEqual(answer.citations[0].source_event_ids, (correction.event_id,))

    async def test_projection_never_restores_erased_evidence(self):
        async def erase():
            await self.memory.forget(memory_ids=(self.original.event_id,), erase=True)

        self.during_ranking = erase
        bundle = await self.memory.recall("Orion pool", valid_at=TARGET, known_at=CUTOFF)
        self.assertEqual(self.ranked, [("Pool A", None)])
        self.assertEqual((bundle.current_state, bundle.relevant_memories), ((), ()))
        self.assertEqual(self.final, [])
