"""SQLite regressions for a write committed while a premise check is in flight."""

import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_memory import AgentMemory
from agent_memory.domain import MemoryQuery, ScopeLevel
from agent_memory.retrieval.evidence_research import (
    EvidenceResearchLoop,
    EvidenceUse,
    PremiseDisposition,
    PremiseReview,
    QueryContract,
    ReaderAssessment,
    premise_review_digest,
)
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.fact_lookup import FactGroup


class SQLitePremiseFreshness(unittest.IsolatedAsyncioTestCase):
    async def test_unchanged_fact_reaches_delivery(self):
        await self._run_case("none", "none")

    async def test_corrected_or_erased_fact_never_reaches_review(self):
        for change in ("correct", "erase"):
            with self.subTest(change=change):
                await self._run_case("reader", change)

    async def test_review_cannot_authorize_corrected_or_erased_fact(self):
        for change in ("correct", "erase"):
            with self.subTest(change=change):
                await self._run_case("review", change)

    async def _run_case(self, stage, change):
        question = "Where should order 17 be sent?"
        fields = {question: FactGroup(ScopeLevel.SESSION, claim_key="order.17.city")}
        start = datetime(2025, 1, 1, tzinfo=UTC)
        path = Path(self.enterContext(TemporaryDirectory())) / "memory.sqlite"
        async with (
            AgentMemory.local(path, fact_questions=fields) as memory,
            AgentMemory.local(path, fact_questions=fields) as writer,
        ):
            original = await writer.remember_fact(
                question, "Chengdu", valid_from=start, idempotency_key="original"
            )
            observations = []

            async def commit_change():
                if change == "correct":
                    await writer.remember_fact(
                        question,
                        "Shanghai",
                        valid_from=start,
                        corrects_id=original.claim_ids[0],
                        idempotency_key="correction",
                    )
                elif change == "erase":
                    await writer.forget(memory_ids=(original.event_id,), erase=True)

            async def read(contract, records, allowance):
                observations.append(("read", tuple(r.text for r in records)))
                if stage == "reader":
                    await commit_change()
                return ReaderAssessment(
                    records[0].text, (EvidenceUse("fact", (records[0].key,)),)
                )

            async def review(contract, assessment, records, allowance):
                observations.append(("review", tuple(r.text for r in records)))
                if stage == "review":
                    await commit_change()
                # Approve the original input, even if the second connection changed it.
                return PremiseReview(
                    premise_review_digest(contract, assessment, records),
                    (PremiseDisposition("fact", "supported", (records[0].key,)),),
                )

            loop = EvidenceResearchLoop(
                SQLiteResearchBackend.from_memory(memory), read, premise_verifier=review
            )
            contract = QueryContract.for_question(MemoryQuery(memory.scope, question))
            result = await loop.answer(contract)
            expected = [("read", ("Chengdu",))]
            if stage != "reader":
                expected.append(("review", ("Chengdu",)))
                events = [(e.stage, e.outcome) for e in result.events]
                self.assertIn(("premise_review", "completed"), events)
            self.assertEqual(observations, expected)
            current = await memory.recall_fact(question)
            if change == "none":
                self.assertEqual((result.status, result.answer), ("answered", "Chengdu"))
                self.assertEqual(current.value, "Chengdu")
                return
            reason = (
                "evidence_changed_before_premise_review"
                if stage == "reader"
                else "evidence_changed_before_delivery"
            )
            self.assertEqual((result.status, result.reason), ("partial", reason))
            self.assertIsNone(result.answer)
            self.assertEqual(result.evidence, ())
            self.assertEqual(result.missing_requirements, ("fact",))
            self.assertEqual(
                (current.status, current.value),
                ("supported", "Shanghai") if change == "correct" else ("unknown", None),
            )


if __name__ == "__main__":
    unittest.main()
