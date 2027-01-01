"""Run the SQLite memory lifecycle offline with PYTHONPATH=src python3.13 examples/v8_runtime.py."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_memory import AgentMemory, ConsolidationResult, PredicateSpec, RuleBasedAtomAdapter
from agent_memory.consolidation.extraction_modes import ExtractionPolicy
from agent_memory.domain import MemoryProposal, SourceAuthority, canonical_json
from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest


def local_pipeline(policy, scope):
    # Both tasks use the same small offline grammar. No model service is needed.
    rules = RuleBasedAtomAdapter("alice")
    router = ModelRouter(
        ModelBinding(
            task=task, adapter_id="reference", endpoint="local", adapter=rules,
            context_tokens=2048, max_output_tokens=128,
        )
        for task in ("extractor", "verifier")
    )

    async def authorize(binding, request, args):
        return binding.adapter is rules and args[0].scope == scope and args[0].actor == "alice"

    # This offline adapter has no tokenizer. Bound the serialized rule input
    # in bytes; real deployments count the complete templated request.
    runtime = ModelRuntime(
        router, authorize=authorize, count_input=lambda b, args: len(canonical_json(args).encode()),
    )

    def resolve(task, method=None):
        request = RouteRequest(
            task=task, endpoint="local", authorized_ids=frozenset({"reference"}),
            input_tokens=1984, output_tokens=64, extract_method=method,
        )
        return runtime.bind(request)

    return policy.pipeline(resolve("extractor", "generate_atoms"), resolve("verifier"))


async def run(path: Path):
    async with AgentMemory.local(path) as memory:
        text = "Atlas uses blue."
        source = await memory.observe(text, idempotency_key="atlas-color")
        # The host confirms this claim and links it to the observed text.
        claim = MemoryProposal(
            scope=memory.scope, key="atlas.color", value="blue", text=text,
            source_event_ids=(source.event_id,), expected_version=0,
        )
        await memory.consolidate(ConsolidationResult(claims=(claim,)))
        print("Atlas color:", (await memory.recall("Atlas")).current_state[0].value)

        # A typed observation runs generation, review and admission in one call.
        policy = ExtractionPolicy([PredicateSpec("home_city")], mode="guided")
        authority = SourceAuthority("login", subjects=("alice",), predicates=("home_city",))
        receipt = await memory.observe(
            "I currently live in Shanghai.", actor="alice", idempotency_key="alice-city",
            pipeline=local_pipeline(policy, memory.scope), authority=authority, policy=policy,
        )
        print("City admission:", receipt.decisions[0].action)
        await memory.forget(memory_ids=(source.event_id,), erase=True)
        print("After erasing Atlas:", [claim.value for claim in await memory.state()])
        await memory.forget(memory_ids=(receipt.admission.event_id,), erase=True)
        print("Remaining claims:", len(await memory.state()))


if __name__ == "__main__":
    with TemporaryDirectory() as root:
        asyncio.run(run(Path(root) / "memory.db"))
