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


if __name__ == "__main__":
    main()
