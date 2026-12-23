from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from agent_memory import AgentMemory, MemoryScope
from agent_memory.retrieval.evidence import SourceEvidence, SourceSpan
from experiments.public_longmemeval.v8_reviewed_amendments import Claim, Field, Review, compile_premises


class Amendments(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.scope = MemoryScope("customer", session_id="one")
        self.at = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.room = Field("Atlas", "room")
        self.cost = Field("Atlas", "cost")
        self.question = "Atlas meeting"
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.m = await self.enterAsyncContext(AgentMemory.local(Path(tmp.name)/"a.db", scope=self.scope))
        texts = ["Atlas meeting room West.", "Atlas meeting room changed to East.",
                 "Atlas meeting cost is not final.", "Atlas meeting notes for project Vega."]
        self.rows = []
        for text, field in zip(texts, (self.room, self.room, self.cost, Field("Vega", "room")), strict=True):
            result = await self.m.remember(text)
            ref = SourceEvidence(result.event_id, sha256(text.encode()).hexdigest(), len(text),
                                 SourceSpan(0, len(text)))
            self.rows.append(Review(self.scope, ref, (Claim(field),)))
        self.bundle = await self.m.recall(self.question)
        self.assertEqual(len(self.bundle.relevant_memories), 4)

    def selected(self, *rows):
        return set(compile_premises(self.bundle, scope=self.scope, fields=(self.room,),
                                    at=self.at, reviews=rows)[0][0])

    def test_preserve_contradiction_drop_only_disjoint(self):
        a,b,c,d = self.rows
        self.assertEqual(self.selected(a,b,c,d), {a.source,b.source})
        self.assertEqual(self.selected(a,b,c,replace(d,claims=d.claims+b.claims)),
                         {a.source,b.source,d.source})

    def test_unknown_keeps_whole_pool(self):
        self.assertEqual(len(self.selected(*self.rows[:2])), 4)

    def test_transitive_predecessors_and_validity_boundary(self):
        a,b,c,d = self.rows
        expired = replace(a, claims=(Claim(self.room, end=self.at),))
        future = replace(d, claims=(Claim(self.room, start=self.at+timedelta(seconds=1)),))
        self.assertEqual(self.selected(expired,b,c,future), {b.source})
        self.assertEqual(self.selected(expired,replace(b,dependencies=(a.source,)),c,future),
                         {a.source,b.source})
        self.assertEqual(len(self.selected(replace(expired,dependencies=(c.source,)),
                                           replace(b,dependencies=(a.source,)),c,future)), 3)

    def test_stale_or_mixed_inventory_rejected(self):
        a,b,c,d = self.rows
        for wrong in (replace(a,scope=MemoryScope("different")),
                      replace(a,source=replace(a.source,revision="a"*64)),
                      replace(a,dependencies=(replace(c.source,revision="a"*64),))):
            self.assertRaises(ValueError,self.selected,wrong,b,c,d)
        self.assertRaises(ValueError,self.selected,a,a,b,c,d)
        self.assertRaises(ValueError,self.selected,c,d)
        self.assertRaises(ValueError, Claim,self.room,self.at,self.at)
        self.assertRaises(ValueError, Claim,self.room,self.at.replace(tzinfo=None))

    async def test_erased_correction_cannot_be_replayed(self):
        await self.m.forget(memory_ids=(self.rows[1].source.source_id,),erase=True)
        self.bundle = await self.m.recall(self.question)
        self.assertRaises(ValueError,self.selected,*self.rows)

    def test_reviewed_fragments_keep_both_versions_and_unknown_restores_whole(self):
        a,b,c,d = self.rows
        first = replace(a.source, span=SourceSpan(0, 5))
        last = replace(a.source, span=SourceSpan(19, a.source.source_chars))
        sliced = replace(a, fragments=(first, last))
        self.assertEqual(self.selected(sliced,b,c,d), {first,last,b.source})
        # Unknown dependencies require every full turn, even reviewed sources.
        self.assertEqual(self.selected(sliced,b,c), {r.source for r in self.rows})

    def test_reviewed_fragments_reject_wrong_identity_and_overlap(self):
        a,b,_,_ = self.rows
        first = replace(a.source, span=SourceSpan(0, 5))
        overlap = replace(a.source, span=SourceSpan(4, 8))
        for fragments in ((b.source,), (replace(first, revision="a"*64),),
                          (first, overlap), (first, first)):
            with self.assertRaises(ValueError):
                replace(a, fragments=fragments)
