from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from agent_memory import AgentMemory, MemoryScope
from experiments.public_longmemeval.v8_explicit_changes import infer_changes
from experiments.public_longmemeval.v8_reviewed_amendments import Field, compile_premises


class Explicit(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.scope = MemoryScope("demo", session_id="session")
        self.room = Field("Atlas", "room")
        self.fields = (self.room, Field("Atlas", "cost"), Field("Vega", "room"))
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.m = await self.enterAsyncContext(AgentMemory.local(Path(tmp.name)/"x.db", scope=self.scope))

    async def pool(self, *texts, question="Atlas room"):
        ids = [(await self.m.remember(t)).event_id for t in texts]
        bundle = await self.m.recall(question)
        self.assertEqual(set(ids), {r.id for r in bundle.relevant_memories})
        return bundle, ids

    def detect(self, bundle):
        return infer_changes(bundle, scope=self.scope, vocabulary=self.fields)

    def selected(self, bundle):
        group = compile_premises(bundle, scope=self.scope, fields=(self.room,), at=datetime.now(timezone.utc),
                                 reviews=self.detect(bundle))
        return {s.source_id for s in group[0][0]}

    async def test_chain_independent_of_ranking(self):
        b, ids = await self.pool("Atlas room is West.", "Vega room is West.", "Atlas cost is 80.",
                                 "Atlas room changed from West to East.", "Atlas room moved to North.")
        b = replace(b, relevant_memories=tuple(reversed(b.relevant_memories)))
        edges = [(r.source.source_id, d.source_id) for r in self.detect(b) for d in r.dependencies]
        self.assertEqual(edges, [(ids[3], ids[0]), (ids[4], ids[3])])
        self.assertEqual(self.selected(b), {ids[0], ids[3], ids[4]})

    async def test_chinese(self):
        self.room = Field("星云", "地点")
        self.fields = (self.room,)
        b, ids = await self.pool("星云的地点是北京。", "星云地点从北京改为成都。", "星云地点更正为上海。",
                                 question="星云地点")
        rows = self.detect(b)
        self.assertEqual([r.source.source_id for r in rows], ids)
        self.assertEqual(rows[-1].dependencies, (rows[1].source,))
        self.assertEqual(rows[1].dependencies, (rows[0].source,))

    async def test_uncertain_claims_keep_entire_pool(self):
        b, ids = await self.pool("Atlas room is West.", "Atlas cost is 90.",
                                 "Atlas room was not changed to East.", "Atlas room changed to East?",
                                 "Atlas room changed to East if approved.")
        self.assertEqual(len(self.detect(b)), 2)
        self.assertEqual(self.selected(b), set(ids))

    async def test_wrong_subject_cannot_supply_predecessor(self):
        b, _ = await self.pool("Vega room is West.", "Atlas room changed from West to East.")
        self.assertRaisesRegex(ValueError, "predecessor", self.detect, b)

    async def test_conflicting_old_value(self):
        b, _ = await self.pool("Atlas room is West.", "Atlas room moved from South to East.")
        self.assertRaisesRegex(ValueError, "predecessor", self.detect, b)

    async def test_tie_has_no_order(self):
        b, _ = await self.pool("Atlas room is West.", "Atlas room changed to East.")
        t = b.relevant_memories[0].occurred_at
        tied = replace(b, relevant_memories=tuple(replace(m, occurred_at=t) for m in b.relevant_memories))
        self.assertRaises(ValueError, self.detect, tied)

    async def test_conflicting_assertion_cannot_create_implicit_change(self):
        b, _ = await self.pool("Atlas room is West.", "Atlas room is South.", "Atlas room moved to East.")
        self.assertRaisesRegex(ValueError, "conflicting assertions", self.detect, b)

    async def test_negated_chinese_does_not_supersede(self):
        self.room = Field("星云", "地点")
        self.fields = (self.room,)
        b, ids = await self.pool("星云地点是北京。", "星云地点未改为上海。", "星云地点改为成都的计划取消。",
                                 question="星云地点")
        self.assertEqual(len(self.detect(b)), 1)
        self.assertEqual(self.selected(b), set(ids))
