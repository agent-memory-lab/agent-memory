"""Phase 01B. Exercise the registered fact path with real SQLite revisions."""

import json
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import ScopeLevel
from agent_memory.retrieval.fact_lookup import FactGroup

QUESTION = "Which pool serves Orion?"
POOL = "orion.pool"


def instant(month, day=1):
    return datetime(2025, month, day, tzinfo=UTC)


class OrionHistoryTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        self.path = home / "orion.db"
        self.questions = {QUESTION: FactGroup(ScopeLevel.SESSION, claim_key=POOL)}
        self.memory = await self._open("planning")
        self.initial = await self._observe(7, instant(7), "A")
        self.switch = await self._observe(9, instant(9), "B")
        self.correction = await self._correct()

    async def _open(self, session):
        return await self.enterAsyncContext(AgentMemory.local(
            self.path, scope=MemoryScope("orion", session_id=session),
            fact_questions=self.questions, require_delivery_guard=True,
        ))

    async def _observe(self, month, start, value, corrects=None):
        text = json.dumps({POOL: value, "effective": start.date().isoformat()})
        claim = {
            "key": POOL, "value": value, "text": text,
            "valid_from": start.isoformat(), "corrects_id": corrects,
        }
        # Only the writer clocks are controlled. Reads, revision joins and
        # authorization still use the real repository and delivery checks.
        with (
            patch("agent_memory.kernel.utc_now", return_value=instant(month)),
            patch("agent_memory.retrieval.temporal_history.utc_now", return_value=instant(month)),
        ):
            return await self.memory.remember(
                text, claims=(claim,), idempotency_key=f"orion-{month}",
            )

    async def _correct(self):
        return await self._observe(11, instant(8, 15), "B", self.switch.claim_ids[0])

    async def _read(self, month, target=instant(8, 20), memory=None):
        return await (memory or self.memory).recall_fact(
            QUESTION, valid_at=target, known_at=instant(month),
        )

    def _assert_source(self, answer, value, receipt):
        self.assertEqual((answer.status, answer.value), ("supported", value))
        self.assertEqual(len(answer.citations), 1)
        self.assertEqual(answer.citations[0].memory_id, receipt.claim_ids[0])
        self.assertEqual(answer.citations[0].source_event_ids, (receipt.event_id,))

    async def test_correction_changes_past_state_only_when_known(self):
        self._assert_source(await self._read(10), "A", self.initial)
        self._assert_source(await self._read(12), "B", self.correction)
        self._assert_source(await self._read(10), "A", self.initial)

    async def test_same_value_but_different_evidence_after_correction(self):
        target = instant(9, 3)
        self._assert_source(await self._read(10, target), "B", self.switch)
        self._assert_source(await self._read(12, target), "B", self.correction)

    async def test_effective_and_knowledge_boundaries_are_inclusive(self):
        self._assert_source(await self._read(11, instant(8, 14)), "A", self.initial)
        self._assert_source(await self._read(11, instant(8, 15)), "B", self.correction)

    async def test_replaying_correction_keeps_the_source_and_claim(self):
        replay = await self._correct()
        self.assertTrue(replay.duplicate)
        self.assertEqual(replay.event_id, self.correction.event_id)
        self.assertEqual(replay.claim_ids, self.correction.claim_ids)
        self._assert_source(await self._read(12), "B", self.correction)

    async def test_erased_correction_never_falls_back_to_a_superseded_answer(self):
        erased = await self.memory.forget(memory_ids=(self.correction.event_id,), erase=True)
        self.assertEqual(erased.affected_events, 1)
        answer = await self._read(12)
        self.assertEqual((answer.status, answer.value, answer.citations), ("unknown", None, ()))
        self._assert_source(await self._read(10), "A", self.initial)

    async def test_other_session_cannot_read_the_project_or_correction(self):
        other = await self._open("unrelated")
        for month in (10, 12):
            answer = await self._read(month, memory=other)
            self.assertEqual((answer.status, answer.value, answer.citations), ("unknown", None, ()))
