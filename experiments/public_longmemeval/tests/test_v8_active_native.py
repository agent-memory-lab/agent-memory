"""Real native store, deterministic Reader, no network or model dependencies."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent_memory import AgentMemory, MemoryScope
from experiments.public_longmemeval.v8_active_native import answer_current


def count(text):
    return len(text.encode())


class TestNativeActive(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = self.enterContext(TemporaryDirectory())
        self.path = Path(self.root) / "dev.db"
        self.memory = await self.enterAsyncContext(AgentMemory.local(
            self.path, scope=MemoryScope("reader", session_id="first"),
            require_delivery_guard=True))
        self.a = await self.memory.remember("Deployment briefing references violet.")
        self.b = await self.memory.remember("Violet specialist is Mei.")

    async def ask(self, *values, question="deployment", invalidate=None, **options):
        self.prompts = []
        planned = iter(values)

        async def predict(text):
            self.prompts.append(text)
            if invalidate is not None and len(self.prompts) == len(values):
                await self.memory.forget(memory_ids=(invalidate.event_id,), erase=True)
            return next(planned), count(text), 6

        res = await answer_current(self.memory, question, count, predict, **options)
        self.assertEqual(len(self.prompts), len(values), res)
        self.assertEqual(res.calls, len(values), res)
        self.assertEqual(res.input_tokens, sum(map(count, self.prompts)))
        self.assertEqual(res.output_tokens, 6 * res.calls)
        self.assertEqual(res.unknown_usage, 0)
        self.assertFalse(res.entailment_verified)
        return res

    async def test_native_search_and_citations(self):
        result = await self.ask("MISS|1|violet specialist", "1,2: Mei")
        self.assertNotIn("Mei", self.prompts[0])
        self.assertIn("Mei", self.prompts[1])
        self.assertEqual((result.answer, result.state, result.probes), ("Mei", "missing", 1))
        self.assertEqual([s for s, _ in result.citations], [self.a.event_id, self.b.event_id])

    async def test_no_search_after_sufficient(self):
        result = await self.ask("OK|1|-", "1: violet")
        self.assertEqual((result.answer, result.probes), ("violet", 0))

    async def test_stale_after_review(self):
        result = await self.ask("OK|1|-", invalidate=self.a)
        self.assertFalse(result.answer or result.citations)
        self.assertIn("changed_before_delivery", result.reason)

    async def test_stale_after_answer(self):
        result = await self.ask("MISS|1|violet", "1,2: Mei", invalidate=self.b)
        self.assertFalse(result.answer or result.citations)
        self.assertIn("changed_before_delivery", result.reason)

    async def test_scope_and_no_progress(self):
        async with AgentMemory.local(self.path, scope=MemoryScope("other", session_id="second")) as other:
            await other.remember("Deployment briefing confidential amended.")
        result = await self.ask("MISS|1|deployment")
        self.assertEqual(result.reason, "no_new_evidence")
        self.assertNotIn("confidential", self.prompts[0])
        self.assertEqual(result.probes, 1)

    async def test_bad_binding(self):
        self.assertEqual((await self.ask("OK|2|-")).reason, "review_invalid")
        self.assertEqual((await self.ask("MISS|1|violet", "2: Mei")).reason, "missing_anchor")
        self.assertEqual((await self.ask("MISS|1|violet", "1: Mei")).reason, "missing_new_support")
        self.assertEqual((await self.ask("OK|1|-", "2: Mei")).reason, "invalid_citation")
        self.assertEqual((await self.ask("OK|1|-", "ABSTAIN")).reason, "abstain")

    async def test_native_budget(self):
        self.assertEqual((await self.ask(max_tokens=0)).reason, "budget")
        result = await self.ask("MISS|1|violet", max_tokens=820)
        self.assertEqual((result.reason, result.probes), ("budget", 0))
        self.assertFalse(result.answer or result.citations)

    async def test_unmetered_output_is_not_a_free_call(self):
        def invalid(text):
            return "OK|1|-", count(text) + 1, 5
        item = await answer_current(self.memory, "deployment", count, invalid)
        self.assertEqual((item.reason, item.calls, item.unknown_usage), ("invalid_receipt", 1, 1))
        self.assertIsNone(item.answer)

    async def test_uncited_input_erasure_blocks_delivery(self):
        receipt = await self.memory.remember("Deployment has an unrelated note.")
        seen = []

        async def reader(text):
            rows = json.loads(text.split("<|im_start|>user\n")[1].split("<|im_end|>")[0])["evidence"]
            seen.append([body for _, _, body in rows])
            ref = next(i for i, _, body in rows if "violet" in body)
            if len(seen) == 1:
                return f"OK|{ref}|-", count(text), 5
            await self.memory.forget(memory_ids=(receipt.event_id,), erase=True)
            return f"{ref}: violet", count(text), 4

        result = await answer_current(self.memory, "deployment", count, reader)
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(any("unrelated" in body for body in bodies) for bodies in seen))
        self.assertFalse(result.answer or result.citations)
        self.assertIn("changed_before_delivery", result.reason)

    async def test_native_conflicting_claims(self):
        await self.memory.remember("Deployment briefing references Amber instead.")
        result = await self.ask("CONFLICT|1,2|violet", "1,3: Mei")
        self.assertEqual((result.state, result.reason), ("conflict", "missing_anchor"))
        self.assertFalse(result.citations)
        result = await self.ask("CONFLICT|1,2|violet", "ABSTAIN")
        self.assertEqual(result.reason, "abstain")
        self.assertFalse(result.answer)

    async def test_registered_question_cannot_enter_open_retrieval(self):
        from agent_memory.domain import ScopeLevel
        from agent_memory.retrieval.fact_lookup import FactGroup
        policy = FactGroup(ScopeLevel.SESSION, claim_key="orion.pool")
        async with AgentMemory.local(self.path, scope=self.memory.scope,
                                     fact_questions={"deployment": policy}) as memory:
            with self.assertRaisesRegex(ValueError, "registered fact"):
                await answer_current(memory, "deployment", count, None)

    async def test_partial_citation_on_two_attributes(self):
        await self.memory.remember("Deployment window is Friday.")
        partial = await self.ask("OK|1,2|-", "1: Violet on Friday")
        complete = await self.ask("OK|1,2|-", "1,2: Violet on Friday")
        self.assertEqual(partial.reason, "missing_anchor")
        self.assertFalse(partial.answer or partial.citations)
        self.assertEqual(len(complete.citations), 2)
        self.assertFalse(complete.entailment_verified)

    async def test_wrong_subject_is_not_proven_by_citation_count(self):
        await self.memory.remember("A different deployment uses Amber.")
        # Deliberately wrong model. Both sources exist but this does not prove
        # that the two references describe the same deployment.
        result = await self.ask("OK|1,2|-", "1,2: Violet has been renamed Amber.")
        self.assertEqual(result.reason, "hypothesis")
        self.assertFalse(result.entailment_verified)
