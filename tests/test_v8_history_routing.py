"""History requires a capability on the actual serving path."""

from dataclasses import asdict, replace
from datetime import UTC, datetime
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from agent_memory.domain import MemoryQuery, MemoryScope
from agent_memory.retrieval.evidence_research import (
    EvidenceResearchLoop,
    QueryContract,
)
from agent_memory.retrieval.evidence_research_contracts import digest
from agent_memory.retrieval.identity_join import compile_reviewed_day_join
from test_v8_identity_join import approve, snapshot

PAST = datetime(2025, 10, 1, tzinfo=UTC)


class View:
    def __init__(self):
        self.read = AsyncMock(return_value={"availability_status": "valid", "answer": "scoped"})


class HistoryRoutingTests(IsolatedAsyncioTestCase):
    def setUp(self):
        query = MemoryQuery(MemoryScope("orion", session_id="test"), "Orion pool")
        self.contract = QueryContract.for_question(query)
        self.backend = View()
        self.backend.search = AsyncMock()
        self.view = View()
        self.reader = AsyncMock()
        self.loop = EvidenceResearchLoop(self.backend, self.reader, view=self.view)

    def historical(self, **coordinates):
        return replace(self.contract, query=replace(self.contract.query, **coordinates),
                       registered_question="orion:pool")

    async def test_current_view_cannot_substitute_for_historical_answer(self):
        self.backend.supports_history = True
        for axes in (dict(known_at=PAST), dict(valid_at=PAST), dict(known_at=PAST, valid_at=PAST)):
            result = await self.loop.answer(self.historical(**axes))
            self.assertEqual((result.status, result.reason), ("partial", "historical_view_unsupported"))
            self.assertEqual((result.calls, result.view_response, result.evidence), (0, None, ()))
        self.view.read.assert_not_awaited()
        self.backend.search.assert_not_awaited()
        self.reader.assert_not_awaited()

    async def test_truthy_non_boolean_flags_cannot_enable_history(self):
        self.view.supports_history = "false"
        self.backend.supports_history = 1
        c = self.historical(known_at=PAST)
        for contract in (c, replace(c, registered_question=None)):
            result = await self.loop.answer(contract)
            self.assertEqual((result.status, result.calls), ("partial", 0))
        self.view.read.assert_not_awaited()
        self.backend.search.assert_not_awaited()

    async def test_explicit_history_view_receives_both_axes(self):
        self.view.supports_history = True
        c = self.historical(known_at=PAST, valid_at=PAST.replace(month=8))
        result = await self.loop.answer(c)
        self.assertEqual((result.status, result.calls), ("view", 1))
        self.assertEqual(self.view.read.await_args.args[0].query, c.query)
        self.backend.search.assert_not_awaited()

    async def test_current_view_and_ordinary_query_fingerprint_remain_compatible(self):
        c = self.historical()
        result = await self.loop.answer(c)
        self.assertEqual((result.status, result.calls), ("view", 1))
        old_payload = asdict(c)
        del old_payload["identity_review_sha256"]
        self.assertEqual(c.fingerprint, digest(old_payload))
        self.assertNotIn("identity_review_sha256", c.reader_view())

    async def test_new_review_of_same_entities_has_distinct_contract(self):
        snap = await snapshot()
        first = approve(snap)
        updated = replace(first, review_id="review-two")
        a = compile_reviewed_day_join(snap, first)
        b = compile_reviewed_day_join(snap, updated)
        self.assertNotEqual(a.plan.contract.fingerprint, b.plan.contract.fingerprint)
        with self.assertRaisesRegex(ValueError, "reviewed_day_join_mismatch"):
            replace(a, review=updated)
