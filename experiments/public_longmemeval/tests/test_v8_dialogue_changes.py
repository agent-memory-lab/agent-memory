"""Native dialogue recovery. Only host turn identities, no gold relations at inference."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryQuery
from experiments.public_longmemeval.v8_dialogue_changes import DialogueWindow
from experiments.public_longmemeval.v8_explicit_changes import infer_changes
from experiments.public_longmemeval.v8_reviewed_amendments import Field, compile_premises


class Dialogue(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.scope = MemoryScope("lab", session_id="thread")
        self.room = Field("Atlas", "room")
        self.fields = (self.room, Field("Vega", "room"))
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.m = await self.enterAsyncContext(AgentMemory.local(Path(tmp.name)/"dialogue.db", scope=self.scope))

    async def collect(self, *texts, question="Atlas Vega room"):
        ids = tuple([(await self.m.remember(text)).event_id for text in texts])
        window = DialogueWindow(self.scope, ids)
        query = MemoryQuery(self.scope, question)
        expanded = window.expand(query)
        self.assertNotEqual(expanded.request_id, query.request_id)
        b = await self.m.recall(expanded.text)
        self.assertEqual({m.id for m in b.relevant_memories}, set(ids))
        return window, b

    def detect(self, window, bundle):
        return infer_changes(bundle, scope=self.scope, vocabulary=self.fields, dialogue=window)

    async def test_implicit_chinese_chain(self):
        self.room = Field("星云", "地点")
        self.fields = (self.room,)
        w, b = await self.collect("星云地点是北京。", "还是选成都吧。", "不对，是上海。", question="星云地点")
        rows = self.detect(w, replace(b, relevant_memories=tuple(reversed(b.relevant_memories))))
        self.assertEqual(rows[2].dependencies, (rows[1].source,))
        self.assertEqual(rows[1].dependencies, (rows[0].source,))

    async def test_explicit_old_value_beats_recency(self):
        w, b = await self.collect("Atlas room is West.", "Vega room is South.", "Not West, East.")
        rows = self.detect(w, b)
        self.assertEqual(rows[-1].dependencies, (rows[0].source,))
        group = compile_premises(b, scope=self.scope, fields=(self.room,), at=datetime.now(timezone.utc),
                                 reviews=rows)
        self.assertEqual({s.source_id for s in group[0][0]}, {w.event_ids[0], w.event_ids[2]})

    async def test_multiple_active_subjects_do_not_bind_to_last(self):
        w, b = await self.collect("Atlas room is West.", "Vega room is South.", "Actually, make it East.")
        self.assertRaisesRegex(ValueError, "antecedent", self.detect, w, b)

    async def test_hypothetical_blocks_implicit_transfer(self):
        w, b = await self.collect("Atlas room is West.", "Actually, make it East if approved.")
        self.assertRaisesRegex(ValueError, "unresolved", self.detect, w, b)

    async def test_chinese_question_is_not_a_correction(self):
        self.fields = (Field("星云", "地点"),)
        w, b = await self.collect("星云地点是北京。", "还是选成都吗？", question="星云地点")
        self.assertRaisesRegex(ValueError, "unresolved", self.detect, w, b)

    async def test_dropped_turn_reordering_and_other_session_fail_closed(self):
        w, b = await self.collect("Atlas room is West.", "Actually, make it East.", "North instead.")
        for bad in (replace(w, event_ids=w.event_ids[:2]), replace(w, event_ids=w.event_ids[::-1]),
                    replace(w, scope=replace(self.scope, session_id="foreign"))):
            self.assertRaisesRegex(ValueError, "window", self.detect, bad, b)
