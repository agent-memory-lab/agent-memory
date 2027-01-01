"""Public entry points must reuse the existing publication and delivery boundaries."""
import asyncio
from dataclasses import replace

import pytest

from agent_memory import AgentMemory, ConsolidationResult, PredicateSpec, RuleBasedAtomAdapter
from agent_memory.consolidation.extraction_modes import ExtractionPolicy
from agent_memory.domain import (
    ClaimEvidenceUpdate, MemoryProposal, MemoryScope, ProposalStatus, ScopeLevel, SourceAuthority,
)
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest


def test_observe_and_commit_are_source_bound_and_replay_safe(tmp_path):
    async def run():
        async with AgentMemory.local(tmp_path / "memory.db") as memory:
            first = await memory.observe("Atlas uses blue.", idempotency_key="color")
            old = await memory.remember("Atlas uses blue.", idempotency_key="color")
            assert old.duplicate and first.event_id == old.event_id
            proposal = MemoryProposal(
                memory.scope, "atlas.color", "blue", "Atlas uses blue.", (first.event_id,), 0
            )
            batch = ConsolidationResult(claims=(proposal,))
            results = await memory.consolidate(batch)
            assert results[0].status == ProposalStatus.ACCEPTED
            assert await memory.consolidate(batch) == results
            bundle = await memory.recall("Atlas")
            assert results[0].claim_id in {c.id for c in bundle.current_state}
            await memory.forget(memory_ids=(first.event_id,), erase=True)
            assert not (await memory.recall("Atlas")).current_state
            with pytest.raises(ValueError, match="source evidence"):
                await memory.consolidate(batch)
    asyncio.run(run())


def test_consolidation_rejects_partial_cross_scope_and_unhandled_updates(tmp_path):
    async def run():
        async with AgentMemory.local(tmp_path / "memory.db") as memory:
            source = await memory.observe("Item 42")
            p = MemoryProposal(memory.scope, "item", 42, "Item 42", (source.event_id,), 0)
            for bad in (
                replace(p, scope=MemoryScope("foreign", session_id="other")),
                replace(p, scope_level=ScopeLevel.TENANT),
                replace(p, source_event_ids=("nonexistent",)),
            ):
                with pytest.raises(ValueError):
                    await memory.consolidate(ConsolidationResult(claims=(p, bad)))
                assert not await memory.state()
            update = ClaimEvidenceUpdate(memory.scope, "test", 1, (source.event_id,))
            with pytest.raises(ValueError, match="non-publishable"):
                await memory.consolidate(
                    ConsolidationResult(claims=(p,), claim_evidence_updates=(update,))
                )
            with pytest.raises(TypeError):
                await memory.consolidate(ConsolidationResult(claims=[p]))
            with pytest.raises(ValueError, match="oversized"):
                await memory.consolidate(ConsolidationResult(claims=(p,) * 33))
            assert not await memory.state()
    asyncio.run(run())


def test_typed_observe_uses_routed_adapters_and_the_same_admission(tmp_path):
    async def run():
        rules = RuleBasedAtomAdapter("user-7")
        router = ModelRouter([
            ModelBinding(task=task, adapter_id="reference", endpoint="local", adapter=rules,
                         context_tokens=2048, max_output_tokens=128)
            for task in ("extractor", "verifier")
        ])

        def resolve(task):
            return router.resolve(RouteRequest(
                task=task, endpoint="local", authorized_ids=frozenset({"reference"}),
                input_tokens=128, output_tokens=64,
                extract_method="generate_atoms" if task == "extractor" else None,
            )).adapter

        policy = ExtractionPolicy([PredicateSpec("home_city")], mode="guided")
        pipeline = policy.pipeline(resolve("extractor"), resolve("verifier"))
        authority = SourceAuthority("login", subjects=("user-7",), predicates=("home_city",))
        async with AgentMemory.local(tmp_path / "memory.db") as memory:
            with pytest.raises(ValueError, match="typed observation"):
                await memory.observe("我住在杭州", pipeline=pipeline, idempotency_key="address")
            with pytest.raises(ValueError, match="cannot override event_type"):
                await memory.observe("我住在杭州", pipeline=pipeline, authority=authority,
                                     policy=policy, event_type="user.message")
            receipt = await memory.observe("我住在杭州", pipeline=pipeline, authority=authority,
                                           policy=policy, idempotency_key="address")
            assert [d.action for d in receipt.decisions] == ["ACCEPT"]
            replay = await memory.extract_atoms("我住在杭州", pipeline=pipeline, authority=authority,
                                                policy=policy, idempotency_key="address")
            assert replay.admission.event_id == receipt.admission.event_id
            assert [c.value for c in await memory.state()] == ["Hangzhou"]
            await memory.forget(memory_ids=(receipt.admission.event_id,), erase=True)
            assert not await memory.state()
    asyncio.run(run())


@pytest.mark.parametrize("version", [None, "v2", "v5"])
def test_ordinary_endpoint_gaps_do_not_change_packing_version(tmp_path, version):
    async def run():
        options = {"packing_version": version} if version else {}
        async with AgentMemory.local(tmp_path / "memory.db", **options) as memory:
            await memory.observe("The cobalt inspection happened on Monday.")
            await memory.observe("The amber delivery was on Friday.")
            for name, citations in (("amber delivery", 2), ("mauve conference", 1)):
                result = await memory.recall(f"How long from the cobalt inspection to the {name}?")
                assert result.retrieval_metadata["packing_contract"]["version"] == (version or "v2")
                assert len(result.citations) == citations
                groups = result.retrieval_metadata["packing_coverage_plan"]["groups"]
                assert [g["covered"] for g in groups] == [True, citations == 2]
    asyncio.run(run())
