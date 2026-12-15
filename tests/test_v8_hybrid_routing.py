"""End-to-end guarded routing with real SQLite and a deterministic dense fixture."""

import asyncio

import pytest
from test_adaptive_retrieval import SCOPE, plugin
from test_governed_recall_integration import NOW, TrustedResolver, loaded_retriever

from agent_memory import AgentMemory, PluginContext, PluginKind, PluginLoader, PluginResourceLimits
from agent_memory.domain import MemoryChannel, MemoryItem, MemoryKind, MemoryQuery, ScopeLevel
from agent_memory.retrieval.adaptive import AdaptiveRetriever, RetrievalNeeds
from agent_memory.retrieval.entity import EntityReference
from agent_memory.retrieval.fact_lookup import FactGroup
from agent_memory.retrieval.question_router import QuestionRouter
from agent_memory.retrieval.retriever_plugin import register_sqlite_lexical_retriever
from agent_memory.retrieval.semantic import (
    ScopedSemanticMatch,
    SemanticIndexDescriptor,
    SemanticIndexState,
    SemanticRetrieverPlugin,
    SemanticVectorSpec,
    VectorNormalization,
)
from agent_memory.sqlite import SQLiteMemoryRepository


def test_per_request_paths_keep_state_and_recheck_native_sources(tmp_path):
    queries = []

    class Dense:
        def vector_spec(self):
            return SemanticVectorSpec("local", "fixture", 2, VectorNormalization.NONE, "v1")

        async def describe(self):
            return SemanticIndexDescriptor(self.vector_spec(), "v1", SemanticIndexState.READY)

        async def embed_query(self, text):
            queries.append(text)
            return (1.0, 0.0)

        async def search(self, vector, scope, *, limit):
            assert scope == SCOPE and vector == (1.0, 0.0)
            return (ScopedSemanticMatch(
                SCOPE, self.item, MemoryChannel.SEMANTIC, (self.item.id,), 1.0, "v1"
            ),)

    async def run():
        db = tmp_path / "routes.db"
        dense = Dense()
        loader = PluginLoader(core_version="0.1.0")
        register_sqlite_lexical_retriever(loader, SQLiteMemoryRepository(db))
        loader.register(name="semantic-vector", kind=PluginKind.RETRIEVER,
                        factory=lambda: SemanticRetrieverPlugin(dense, dense))
        selected = []

        def choose(query):
            selected.append(query.text)
            return RetrievalNeeds(primary="lexical" if query.text == "car" else "hybrid")

        try:
            for name in ("scoped-lexical", "semantic-vector"):
                await loader.load(name, PluginKind.RETRIEVER,
                                  PluginContext(scope=SCOPE, resource_limits=PluginResourceLimits(),
                                                request_id=name))
            adaptive = AdaptiveRetriever(loader.loaded, TrustedResolver())
            pipeline = adaptive.as_recall_pipeline(select_needs=choose)
            async with AgentMemory.local(
                db, scope=SCOPE, recall_pipeline=pipeline,
                fact_questions={"owner": FactGroup(ScopeLevel.SESSION, claim_key="owner")},
            ) as memory:
                await memory.remember("The car is blue.")
                text = "The automobile runs on electricity."
                receipt = await memory.remember(text)
                dense.item = MemoryItem(receipt.event_id, MemoryKind.EVENT, text, 1.0, NOW)
                await memory.remember("Owner is Ada.", claims=[
                    {"key": "owner", "value": "Ada", "text": "Owner is Ada."}
                ])
                simple = await memory.recall("car")
                assert [i.text for i in simple.relevant_memories] == ["The car is blue."]
                assert simple.retrieval_metadata["adaptive_plugins"] == ("scoped-lexical",)
                assert simple.current_state[0].value == "Ada"
                assert not queries

                both = await memory.recall("car energy")
                assert {i.text for i in both.relevant_memories} == {"The car is blue.", text}
                assert both.retrieval_metadata["adaptive_plugins"] == (
                    "scoped-lexical", "semantic-vector"
                )
                assert both.retrieval_metadata["delivery_guard"]["status"] == "validated"
                assert both.retrieval_metadata["routing_model_calls"] == 0
                assert queries == ["car energy"]

                assert (await memory.recall("owner")).current_state[0].value == "Ada"
                await memory.recall("car energy", valid_at=NOW)
                assert selected == ["car", "car energy"]
                await memory.forget(memory_ids=[receipt.event_id], erase=True)
                stale = await memory.recall("car energy")
                assert stale.retrieval_metadata["delivery_guard"]["removed_count"] == 1
                assert all(i.id != receipt.event_id for i in stale.relevant_memories)
                assert all(c.memory_id != receipt.event_id for c in stale.citations)
        finally:
            await loader.close()

    asyncio.run(run())


def test_explicit_routes_never_add_an_unrequested_or_mixed_plugin():
    mixed = plugin("mixed", ("lexical.search", "semantic.search"))
    lexical = plugin("lexical", ("lexical.search",))
    time = plugin("time", ("temporal.bitemporal",))
    adaptive = AdaptiveRetriever((mixed, lexical, time), TrustedResolver())
    query = MemoryQuery(SCOPE, "all risks yesterday")
    needs = RetrievalNeeds(primary="lexical", temporal=True)
    assert adaptive.plan(query, needs).plugin_names == ("lexical", "time")
    with pytest.raises(ValueError, match="semantic.search"):
        adaptive.plan(query, RetrievalNeeds(primary="hybrid"))
    with pytest.raises(ValueError, match="lexical.search"):
        AdaptiveRetriever((mixed,), TrustedResolver()).plan(query, needs)
    with pytest.raises(ValueError, match="primary"):
        RetrievalNeeds(primary="guess")


def test_fixed_pipeline_fails_closed_for_external_evidence_and_unsupported_constraints(tmp_path):
    adaptive = AdaptiveRetriever((loaded_retriever(SCOPE),), TrustedResolver())
    hard = RetrievalNeeds(entities=(EntityReference("project", "A"),), hard_entity_filter=True)
    with pytest.raises(ValueError, match="hard entity"):
        adaptive.as_recall_pipeline(needs=hard)
    registered = AdaptiveRetriever((), TrustedResolver(), question_router=QuestionRouter(None))
    with pytest.raises(ValueError, match="answer"):
        registered.as_recall_pipeline()
    with pytest.raises(ValueError, match="either"):
        adaptive.as_recall_pipeline(needs=RetrievalNeeds(), select_needs=lambda q: RetrievalNeeds())

    async def asynchronous(query):
        return RetrievalNeeds()

    with pytest.raises(TypeError, match="synchronous"):
        adaptive.as_recall_pipeline(select_needs=asynchronous)

    async def run():
        pipeline = adaptive.as_recall_pipeline(needs=RetrievalNeeds())
        with pytest.raises(NotImplementedError, match="historical"):
            await pipeline.retrieve(MemoryQuery(SCOPE, "history", known_at=NOW), ())
        for invalid, error in ((None, TypeError), (hard, ValueError)):
            bad = adaptive.as_recall_pipeline(select_needs=lambda q, value=invalid: value)
            with pytest.raises(error):
                await bad.retrieve(MemoryQuery(SCOPE, "bad"), ())
        async with AgentMemory.local(
            tmp_path / "guard.db", scope=SCOPE, recall_pipeline=pipeline
        ) as memory:
            with pytest.raises(RuntimeError, match="delivery guard"):
                await memory.recall("external")

    asyncio.run(run())
