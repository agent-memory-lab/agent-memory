"""Pinned native grouped-Reader integration; real SQLite, no model inference."""
import json
from unittest import main

from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from agent_memory.retrieval.evidence import SourceEvidence
from agent_memory.retrieval.evidence_research_reader import (
    GroupedGenerativeEvidenceReader, ResearchModelReply,
)
from .tests import test_v8_reviewed_amendments as fixtures
from .v8_reviewed_amendments import Claim, Review, answer_reviewed, prepare_reviewed


class GroupedReviewed(fixtures.Amendments):
    async def run_grouped(self, when):
        await self.m.forget(memory_ids=tuple(r.source.source_id for r in self.rows), erase=True)
        before = "Atlas meeting room West."
        after = "Atlas meeting room changed to East, except holidays."
        text = before + " Archived notes." * 70 + " " + after
        key = (await self.m.remember(text)).event_id
        whole = SourceEvidence.from_quote(key, text)
        refs = tuple(SourceEvidence.from_quote(key, text, part) for part in (before, after))
        review = Review(self.scope, whole, (Claim(self.room),), fragments=refs)
        baseline = Review(self.scope, whole, (Claim(self.room),))
        sent = []

        def measure(prompt):
            # Complete rendered bytes, a proxy for integration only.
            return (len(prompt.encode()) + 3) // 4

        async def authorize(*_):
            if when == "grant":
                await self.m.forget(memory_ids=(key,), erase=True)
            return True

        async def transport(prompt, allowance):
            sent.append(prompt)
            self.assertEqual(json.loads(prompt.split("INPUT_JSON=", 1)[1]),
                             {"q": self.question, "e": [[[1, before], [2, after]]]})
            self.assertNotIn("Archived notes", prompt)
            if when == "transport":
                await self.m.forget(memory_ids=(key,), erase=True)
            return ResearchModelReply("2: East, except holidays.",
                                      input_tokens=measure(prompt), output_tokens=4)

        adapter = GroupedGenerativeEvidenceReader(transport, count_output=lambda x: len(x.split()))
        binding = ModelBinding(task="reader", endpoint="local", adapter_id="grouped",
                               adapter=adapter, context_tokens=304, max_output_tokens=48,
                               count_mode="exact")
        route = RouteRequest(task="reader", endpoint="local", authorized_ids={"grouped"},
                             input_tokens=256, output_tokens=48, min_count_mode="exact")
        runtime = ModelRuntime(ModelRouter([binding]), authorize=authorize,
                               count_input=lambda b, args: measure(adapter.render(args[0])))
        reader = runtime.bind(route)
        kwargs = dict(fields=(self.room,), at=self.at, reader=reader)
        old = await prepare_reviewed(self.m, self.question, reviews=(baseline,), **kwargs)
        self.assertEqual(old.status, "over_budget")
        preview = await prepare_reviewed(self.m, self.question, reviews=(review,), **kwargs)
        self.assertEqual(preview.status, "covered")
        self.assertEqual(preview.citations, refs)
        self.assertLessEqual(preview.input_tokens, 256)
        self.assertFalse(sent or runtime.receipts)

        result = await answer_reviewed(
            self.m, self.question, reviews=(review,),
            budget=preview.input_tokens - 1 if when == "budget" else 256, **kwargs)
        if when == "normal":
            self.assertEqual(result.status, "proposed")
            self.assertEqual(result.answer, "East, except holidays.")
            self.assertEqual(result.citations, refs)
            self.assertEqual(result.reader_citations, (refs[1],))
            self.assertEqual(result.counted_input, measure(sent[0]))
            self.assertEqual(result.input_tokens, result.counted_input)
        else:
            self.assertEqual(result.status,
                             "over_budget" if when == "budget" else "delivery_changed")
            self.assertFalse(result.answer or result.citations or result.reader_citations)
        self.assertEqual(result.model_calls, int(when in ("normal", "transport")))
        self.assertEqual(len(sent), result.model_calls)

    async def test_native_grouped_normal(self):
        await self.run_grouped("normal")

    async def test_native_grouped_budget(self):
        await self.run_grouped("budget")

    async def test_native_grouped_revoked_before_dispatch(self):
        await self.run_grouped("grant")

    async def test_native_grouped_revoked_during_dispatch(self):
        await self.run_grouped("transport")


if __name__ == "__main__":
    main()
