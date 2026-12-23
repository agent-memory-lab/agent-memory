"""Run against the pinned #71 checkout. No model calls, synthetic byte counter."""
import json
from unittest import main

from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from .tests import test_v8_reviewed_amendments as fixtures
from .v8_reviewed_amendments import prepare_reviewed


class BoundPreview(fixtures.Amendments):
    async def test_compiled_with_final_guard(self):
        async def forbidden(*args):
            raise AssertionError("unexpected dispatch")

        binding = ModelBinding(task="reader", endpoint="local", adapter_id="preview", adapter=forbidden,
                               context_tokens=304, max_output_tokens=48, count_mode="exact")
        route = RouteRequest(task="reader", endpoint="local", authorized_ids={"preview"},
                             input_tokens=256, output_tokens=48, min_count_mode="exact")

        def count(binding, args):
            payload = json.loads(args[0])
            return len(payload["question"].encode()) + sum(len(e["text"].encode()) for e in payload["evidence"])

        runtime = ModelRuntime(ModelRouter([binding]), authorize=forbidden, count_input=count)
        async def run(reviews, cap):
            return await prepare_reviewed(self.m, self.question, fields=(self.room,), at=self.at,
                                          reviews=reviews, reader=runtime.bind(route), budget=cap)

        selected = await run(tuple(self.rows), 80)
        self.assertEqual(selected.status, "covered")
        self.assertEqual(set(selected.citations), {r.source for r in self.rows[:2]})
        for rows, cap in ((tuple(self.rows[:2]), 80), (tuple(self.rows), selected.input_tokens - 1)):
            rejected = await run(rows, cap)
            self.assertEqual(rejected.status, "over_budget")
            self.assertFalse(rejected.citations)
        self.assertFalse(runtime.receipts)

    async def dispatch(self, when=None, budget=256, automatic=False, dialogue=None, auto_dialogue=False, speakers=False):
        from agent_memory.retrieval.evidence_research_contracts import ReaderAssessment
        from .v8_reviewed_amendments import answer_reviewed

        sent = []

        async def change():
            await self.m.remember("Atlas meeting room changed again to North.")

        async def authorize(*args):
            if when == "before":
                await change()
            elif when == "unseen":
                await self.m.remember("Zircon memorandum.")
            return when != "denied"

        async def adapter(prompt, records, allowance):
            sent.append(json.loads(prompt))
            if when == "during":
                await change()
            elif when == "erase":
                await self.m.forget(memory_ids=(self.rows[1].source.source_id,), erase=True)
            return ReaderAssessment(answer="East", model_calls=1, input_tokens=(len(prompt.encode()) + 3) // 4, output_tokens=1)

        binding = ModelBinding(task="reader", endpoint="local", adapter_id="probe", adapter=adapter,
                               context_tokens=304, max_output_tokens=48, count_mode="exact")
        route = RouteRequest(task="reader", endpoint="local", authorized_ids={"probe"},
                             input_tokens=256, output_tokens=48, min_count_mode="exact")
        runtime = ModelRuntime(ModelRouter([binding]), authorize=authorize,
                               count_input=lambda binding, args: (len(args[0].encode()) + 3) // 4)
        mode = {"vocabulary": (self.room,)} if automatic else {"reviews": tuple(self.rows)}
        if speakers:
            from .v8_reviewed_amendments import Field
            mode = dict(vocabulary=(self.room, Field("Vega", "room")), speaker_local=True)
        if dialogue is not None:
            mode["dialogue"] = dialogue
        answer = await answer_reviewed(self.m, self.question, fields=(self.room,), at=self.at,
                                       reader=runtime.bind(route), budget=budget, auto_dialogue=auto_dialogue, **mode)
        self.assertEqual(answer.model_calls, len(sent))
        return answer, sent

    async def test_inferred_dispatch(self):
        from .v8_reviewed_amendments import Field
        self.room = Field("Atlas meeting", "room")
        result, sent = await self.dispatch(automatic=True)
        self.assertEqual(len(sent), 1)
        self.assertEqual(set(result.citations), {r.source for r in self.rows})

    async def test_pronoun_discovery_from_missing_turns(self):
        from .v8_dialogue_changes import DialogueWindow
        from .v8_reviewed_amendments import Field
        await self.m.forget(memory_ids=tuple(r.source.source_id for r in self.rows), erase=True)
        self.room = Field("Orion", "room")
        self.question = "Orion room"
        texts = ("Orion room is West.", "Actually, make that East.", "No, it’s North instead.")
        ids = tuple([(await self.m.remember(t)).event_id for t in texts])
        self.assertEqual([m.id for m in (await self.m.recall(self.question)).relevant_memories], [ids[0]])
        window = DialogueWindow(self.scope, ids)
        result, sent = await self.dispatch(automatic=True, dialogue=window)
        self.assertEqual(result.model_calls, 1)
        self.assertEqual(sent[0]["question"], self.question)
        self.assertEqual({e["text"] for e in sent[0]["evidence"]}, set(texts))
        self.assertEqual({c.source_id for c in result.citations}, set(ids))
        await self.m.forget(memory_ids=(ids[1],), erase=True)
        with self.assertRaisesRegex(ValueError, "window"):
            await self.dispatch(automatic=True, dialogue=window)

    async def test_autonomous_inventory_without_turn_ids(self):
        from agent_memory import AgentMemory, MemoryScope
        from tempfile import TemporaryDirectory
        from pathlib import Path
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.m = await self.enterAsyncContext(AgentMemory.local(Path(tmp.name)/"new.db",
                                             scope=MemoryScope("lab", session_id="auto")))
        texts = ("Atlas room is West.", "Actually, make that East.", "North instead.")
        self.question = "Atlas room"
        for text in texts:
            await self.m.remember(text)
        result, sent = await self.dispatch(automatic=True, auto_dialogue=True)
        self.assertEqual(result.model_calls, 1)
        self.assertEqual({e["text"] for e in sent[0]["evidence"]}, set(texts))
        # This new event does not match either retrieval query.
        changed, sent = await self.dispatch("unseen", automatic=True, auto_dialogue=True)
        self.assertEqual((changed.status, sent), ("delivery_changed", []))

    async def test_interleaved_first_person_only_sends_own_chain(self):
        from agent_memory import AgentMemory, MemoryScope
        from tempfile import TemporaryDirectory
        from pathlib import Path
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.m = await self.enterAsyncContext(AgentMemory.local(Path(tmp.name)/"speakers.db",
                                             scope=MemoryScope("lab", session_id="pair")))
        self.question = "Atlas Vega room"
        for actor, text in (("Atlas", "Atlas room is West."), ("Vega", "Vega room is South."),
                            ("Atlas", "I meant East.")):
            await self.m.remember(text, actor=actor)
        result, sent = await self.dispatch(auto_dialogue=True, speakers=True)
        self.assertEqual(result.model_calls, 1)
        self.assertEqual({e["text"] for e in sent[0]["evidence"]}, {"Atlas room is West.", "I meant East."})

    async def test_accounted_reader(self):
        result, sent = await self.dispatch()
        self.assertEqual(result.answer, "East")
        self.assertEqual(len(sent), 1)
        self.assertEqual(set(result.citations), {r.source for r in self.rows[:2]})
        self.assertEqual(result.input_tokens, result.counted_input)
        self.assertLessEqual(result.input_tokens, 256)
        rejected, sent = await self.dispatch(budget=result.input_tokens - 1)
        self.assertEqual((rejected.status, sent), ("over_budget", []))

    async def test_new_correction_before_send(self):
        result, sent = await self.dispatch("before")
        self.assertEqual((result.status, sent), ("delivery_changed", []))

    async def test_new_correction_during_read(self):
        result, sent = await self.dispatch("during")
        self.assertEqual((result.status, len(sent)), ("delivery_changed", 1))
        self.assertFalse(result.answer or result.citations)

    async def test_erased_during_read(self):
        result, sent = await self.dispatch("erase")
        self.assertEqual((result.status, len(sent)), ("delivery_changed", 1))
        self.assertFalse(result.answer or result.citations)

    async def test_denied_reader(self):
        with self.assertRaises(PermissionError):
            await self.dispatch("denied")


if __name__ == "__main__":
    main()
