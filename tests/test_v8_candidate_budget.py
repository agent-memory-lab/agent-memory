"""Opt-in candidate budgets must not change with final packing budgets."""

import asyncio
from dataclasses import replace

import pytest
from test_adaptive_retrieval import SCOPE, plugin
from test_governed_recall_integration import NOW, TrustedResolver

from agent_memory import AgentMemory, PluginContext, PluginKind, PluginLoader, PluginResourceLimits
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.adaptive import AdaptiveRetriever, RetrievalNeeds
from agent_memory.retrieval.retriever_plugin import register_sqlite_lexical_retriever
from agent_memory.sqlite import SQLiteMemoryRepository


@pytest.mark.parametrize("value", [True, 63, 2**31, 128.0])
def test_invalid_candidate_budget(value):
    with pytest.raises(ValueError, match="candidate_token_budget"):
        RetrievalNeeds(candidate_token_budget=value)


def test_fixed_hybrid_candidate_query_is_independent_of_delivery_limits():
    async def run():
        lex = plugin("lexical", ("lexical.search",))
        dense = plugin("dense", ("semantic.search",))
        adaptive = AdaptiveRetriever((lex, dense), TrustedResolver(), max_candidates=64)
        low = MemoryQuery(SCOPE, "risk", limit=1, token_budget=64, include_current_state=False)
        high = replace(low, limit=8, token_budget=2048)
        needs = RetrievalNeeds(primary="hybrid", candidate_token_budget=1024)

        for query in (low, high):
            result = await adaptive.retrieve_partial(query, needs=needs)
            assert result.plan.candidate_capacity == 64
            assert result.bundle.retrieval_metadata["candidate_limit"] == 32
            assert result.bundle.retrieval_metadata["candidate_token_budget"] == 1024
            assert result.bundle.token_estimate <= query.token_budget
            assert len(result.bundle.relevant_memories) <= query.limit

        expected = replace(low, limit=32, token_budget=1024)
        assert lex.instance.queries == dense.instance.queries == [expected, expected]

        # Explicit opt-in never changes the historical default formula.
        assert adaptive.plan(low).candidate_capacity == 16
        assert adaptive.plan(high).candidate_capacity == 64
        with pytest.raises(ValueError, match="historical candidate budget"):
            adaptive.plan(replace(low, known_at=NOW), needs)

    asyncio.run(run())


def test_native_sqlite_candidate_wave_stays_fixed_and_delivery_rechecks(tmp_path):
    class RecordingResolver(TrustedResolver):
        def __init__(self):
            self.waves = []

        async def resolve(self, scope, candidates):
            self.waves.append(tuple((c.item.id, c.item.text, c.method_ranks,
                                     c.item.metadata.get("source_revision"))
                                    for c in candidates))
            return await super().resolve(scope, candidates)

    async def run():
        db = tmp_path / "fixed-candidate-budget.db"
        loader = PluginLoader(core_version="0.1.0")
        register_sqlite_lexical_retriever(loader, SQLiteMemoryRepository(db))
        try:
            await loader.load("scoped-lexical", PluginKind.RETRIEVER,
                              PluginContext(scope=SCOPE, resource_limits=PluginResourceLimits(max_candidates=32),
                                            request_id="fixed-budget"))
            resolver = RecordingResolver()
            adaptive = AdaptiveRetriever(loader.loaded, resolver, max_candidates=32)
            pipeline = adaptive.as_recall_pipeline(
                needs=RetrievalNeeds(primary="lexical", candidate_token_budget=1024))
            async with AgentMemory.local(db, scope=SCOPE, recall_pipeline=pipeline) as memory:
                records = [await memory.remember("Atlas schedule " + str(i)) for i in range(3)]
                low = await memory.recall("Atlas", limit=1, token_budget=64)
                high = await memory.recall("Atlas", limit=8, token_budget=1024)
                for bundle, limit, budget in ((low, 1, 64), (high, 8, 1024)):
                    assert bundle.retrieval_metadata["delivery_guard"]["status"] == "validated"
                    assert bundle.retrieval_metadata["candidate_limit"] == 32
                    assert bundle.retrieval_metadata["candidate_token_budget"] == 1024
                    assert len(bundle.relevant_memories) <= limit
                    assert bundle.token_estimate <= budget
                assert len(resolver.waves) == 2
                assert resolver.waves[0] == resolver.waves[1]
                assert {row[0] for row in resolver.waves[0]} == {r.event_id for r in records}
                assert {item.id for item in high.relevant_memories} == {r.event_id for r in records}
                await memory.forget(memory_ids=[records[0].event_id], erase=True)
                fresh = await memory.recall("Atlas", limit=8, token_budget=1024)
                assert fresh.retrieval_metadata["delivery_guard"]["status"] == "validated"
                assert records[0].event_id not in {item.id for item in fresh.relevant_memories}
        finally:
            await loader.close()

    asyncio.run(run())
