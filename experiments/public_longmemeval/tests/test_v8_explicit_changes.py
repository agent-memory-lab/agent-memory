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

    def lines(self, bundle):
        return infer_changes(bundle, scope=self.scope, vocabulary=self.fields, independent_lines=True)

    async def test_independent_lines_bind_each_predecessor_and_keep_source_dependencies(self):
        text = ("Atlas room is West.\nAtlas cost is 80.\nVega room is North.\n"
                "Atlas room changed from West to East.")
        bundle, _ = await self.pool(text)
        self.assertEqual(self.detect(bundle), ())
        rows = self.lines(bundle)
        self.assertEqual(rows[0].dependencies, ())
        selected = compile_premises(bundle, scope=self.scope, fields=(self.room,),
                                    at=datetime.now(timezone.utc), reviews=rows)[0][0]
        self.assertEqual([text[r.span.start:r.span.end] for r in selected],
                         ["Atlas room is West.", "Atlas room changed from West to East."])
        await self.m.remember("Atlas room changed from East to South.")
        fresh = await self.m.recall("Atlas room")
        rows = self.lines(fresh)
        self.assertEqual(rows[1].dependencies, (rows[0].source,))
        selected = compile_premises(fresh, scope=self.scope, fields=(self.room,),
                                    at=datetime.now(timezone.utc), reviews=rows)[0][0]
        self.assertEqual(set(selected), set(rows[0].fragments + rows[1].fragments))

    async def test_unknown_line_prevents_partial_review_of_entire_inventory(self):
        bundle, ids = await self.pool(
            "Atlas room is West.\nAtlas cost is 80.",
            "Atlas room changed from West to East.\nAtlas room is East except holidays.",
            "Atlas room is West.\n\nAtlas cost is 90.",
            "Atlas room changed to South.",
        )
        rows = self.lines(bundle)
        self.assertEqual(len(rows), 1)
        selected = compile_premises(bundle, scope=self.scope, fields=(self.room,),
                                    at=datetime.now(timezone.utc), reviews=rows)[0][0]
        self.assertEqual({s.source_id for s in selected}, set(ids))
        self.assertTrue(all(s.span.start == 0 and s.span.end == s.source_chars for s in selected))
        with self.assertRaises(ValueError):
            infer_changes(bundle, scope=self.scope, vocabulary=self.fields,
                          independent_lines=True, dialogue=object())

    async def test_independent_lines_reject_cross_field_or_conflicting_predecessor(self):
        for first in ("Atlas cost is West.", "Vega room is West.", "Atlas room is North."):
            with self.subTest(first=first):
                b, ids = await self.pool(first + "\nAtlas room changed from West to East.")
                with self.assertRaisesRegex(ValueError, "predecessor"):
                    self.lines(b)
                await self.m.forget(memory_ids=tuple(ids), erase=True)

    async def test_record_lines_chinese_values_require_exact_vocabulary(self):
        self.room = Field("星云", "地点")
        self.fields = (self.room, Field("星云", "颜色"))
        text = "星云的地点是北京。\n星云的颜色是白色。\n星云的地点从北京改为成都。"
        b, _ = await self.pool(text, question="星云地点")
        self.assertEqual(self.lines(b), ())
        options = dict(scope=self.scope, vocabulary=self.fields, independent_lines=True,
                       chinese_values=("北京", "成都", "白色"))
        rows = infer_changes(b, **options)
        selected = compile_premises(b, scope=self.scope, fields=(self.room,),
                                    at=datetime.now(timezone.utc), reviews=rows)[0][0]
        self.assertEqual([text[r.span.start:r.span.end] for r in selected],
                         ["星云的地点是北京。", "星云的地点从北京改为成都。"])
        await self.m.remember("星云的地点是成都但有例外。")
        await self.m.remember("星云地点改为成都。")
        fresh = await self.m.recall("星云地点")
        self.assertEqual(len(fresh.relevant_memories), 3)
        self.assertEqual(infer_changes(fresh, **options), rows)

    async def test_record_lines_reject_ties_and_field_prefix_confusion(self):
        b, _ = await self.pool("Atlas room is West.", "Atlas room changed from West to East.")
        t = b.relevant_memories[0].occurred_at
        tied = replace(b, relevant_memories=tuple(replace(m, occurred_at=t) for m in b.relevant_memories))
        with self.assertRaises(ValueError):
            self.lines(tied)
        self.fields = (Field("Atlas", "room is"),)
        self.assertEqual(self.lines(b), ())
