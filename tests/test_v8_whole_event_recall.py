"""Whole-event max pooling, independent lexical hits and native final guards."""
import asyncio
from dataclasses import replace

import pytest
from test_governed_recall_integration import TrustedResolver
from test_v8_sqlite_semantic import Encoder, SCOPE, SPEC

from agent_memory import (
    AgentMemory, MemoryScope, PluginContext, PluginKind, PluginLoader, PluginResourceLimits,
)
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.adaptive import AdaptiveRetriever, RetrievalNeeds
from agent_memory.retrieval.evidence import SourceEvidence
from agent_memory.retrieval.joint_packing import JointFocus
from agent_memory.retrieval.retriever_plugin import register_sqlite_lexical_retriever
from agent_memory.retrieval.semantic import SemanticRetrieverPlugin
from agent_memory.retrieval.sqlite_semantic import SQLiteSemanticIndex, StaleSemanticSource
from agent_memory.sqlite import SQLiteMemoryRepository


class WindowEncoder(Encoder):
    def __init__(self):
        self.calls = []

    async def embed(self, texts):
        self.calls.append(texts)
        return [(1, 0) if "quartz" in t else (3, 4) if "basalt" in t else (0, 1)
                for t in texts]


async def stored(path, texts, batch=None):
    async with AgentMemory.local(path, scope=SCOPE) as memory:
        docs = {(await memory.observe(t)).event_id: t for t in texts}
    index = SQLiteSemanticIndex(
        SQLiteMemoryRepository(path), SCOPE, SPEC, "g1",
        whole_events=True, vector_batch_size=batch,
    )
    await index.initialize()
    return index, docs


@pytest.mark.parametrize("batch", [None, 32])
def test_window_maximum_distinct_top_k_and_reopen(tmp_path, batch):
    async def run():
        text = ("quartz " * 585 + "!")  # exactly 4096, all five windows match
        tail = "xyz " * 254 + "💡修正 quartz"
        index, docs = await stored(tmp_path / "m", [text, "basalt", "snow", tail], batch)
        encoder = WindowEncoder()
        assert await index.index_events(docs, encoder) == 4
        assert list(map(len, encoder.calls[0])) == [1024] * 4 + [512, 6, 4, 1024, len(tail) - 896]
        first, second, _, last = docs
        fresh = replace(index)
        for hits in await asyncio.gather(
            fresh.search((1, 0), SCOPE, limit=3), fresh.search((0, 1), SCOPE, limit=1)
        ):
            assert len({h.item.id for h in hits}) == len(hits)
            for hit in hits:
                source = SourceEvidence.for_stored_event(hit.item)
                assert source.matches_source(hit.item.text, docs[hit.item.id])
                assert source.indexed_identity(hit.item.metadata) == hit.item.metadata["candidate_identity"]
                assert hit.item.text == docs[hit.item.id]
        top = await fresh.search((1, 0), SCOPE, limit=3)
        assert [h.item.id for h in top] == [*sorted((first, last)), second]
        assert [h.score for h in top] == pytest.approx([1, 1, 0.6])
        assert not await replace(index, whole_events=False).search((1, 0), SCOPE, limit=2)
        await fresh.invalidate([first])
        assert [h.item.id for h in await index.search((1, 0), SCOPE, limit=2)] == [last, second]
    asyncio.run(run())


@pytest.mark.parametrize("mode", ["lexical", "hybrid"])
def test_joint_whole_event_is_fused_once_and_rechecked_before_delivery(tmp_path, mode):
    async def run():
        path = tmp_path / "memory.db"
        text = "original: amber. " + "path " * 350 + "修正💡 quartz except on Friday."
        index, docs = await stored(path, [text, "basalt"])
        encoder = WindowEncoder()
        await index.index_events(docs, encoder)
        first = next(iter(docs))
        loader = PluginLoader(core_version="0.1.0")
        register_sqlite_lexical_retriever(loader, index.repository, whole_events=True)
        loader.register(name="semantic-vector", kind=PluginKind.RETRIEVER,
                        factory=lambda: SemanticRetrieverPlugin(encoder, index))
        try:
            for name in ("scoped-lexical", "semantic-vector"):
                await loader.load(name, PluginKind.RETRIEVER, PluginContext(
                    scope=SCOPE, resource_limits=PluginResourceLimits(), request_id=name,
                ))
            focus = JointFocus((("amber",), ("Friday",)))
            pipeline = AdaptiveRetriever(loader.loaded, TrustedResolver()).as_recall_pipeline(
                needs=RetrievalNeeds(primary=mode, joint_focus=focus)
            )
            async with AgentMemory.local(path, scope=SCOPE, recall_pipeline=pipeline) as memory:
                bundle = await memory.recall("quartz", limit=1, token_budget=2000)
                assert [m.text for m in bundle.relevant_memories] == [text]
                assert not focus.missing_from(bundle)
                assert bundle.retrieval_metadata["delivery_guard"]["status"] == "validated"
                assert not bundle.retrieval_metadata["degraded"]
                assert [c.source_event_ids for c in bundle.citations] == [(first,)]
                small = await memory.recall("quartz", limit=1, token_budget=64)
                assert first not in [m.id for m in small.relevant_memories]
                assert focus.missing_from(small) == (0, 1)
                query = MemoryQuery(SCOPE, "quartz", limit=1, token_budget=2000)
                selected = await pipeline.retrieve(query, ())
                await memory.forget(memory_ids=[first], erase=True)
                guarded = await memory._provider.guard_pipeline_delivery(query, selected)
                assert not guarded.relevant_memories and not guarded.citations
                assert focus.missing_from(guarded) == (0, 1)
                assert first not in [h.item.id for h in await index.search((1, 0), SCOPE, limit=2)]
        finally:
            await loader.close()
    asyncio.run(run())


def test_window_authority_capacity_and_atomicity(tmp_path):
    async def run():
        path = tmp_path / "memory.db"
        text = "a " * 1100
        index, docs = await stored(path, [text, "basalt"])
        encoder = WindowEncoder()
        first, second = docs
        with pytest.raises(TypeError):
            replace(index, whole_events=1)
        with pytest.raises(ValueError):
            await index.index_events({first: "z" * 4097}, encoder)
        with pytest.raises(ValueError, match="128 windows"):
            await index.index_events({str(i): "z" * 4096 for i in range(26)}, encoder)
        with pytest.raises(StaleSemanticSource):
            await replace(index, scope=MemoryScope("other")).index_events(docs, encoder)
        with pytest.raises(StaleSemanticSource):
            await index.index_events({first: text[:1024]}, encoder)
        assert not encoder.calls

        class Partial(WindowEncoder):
            async def embed(self, texts):
                return (await super().embed(texts))[:-1]

        with pytest.raises(ValueError, match="batch"):
            await index.index_events(docs, Partial())
        assert not await index.search((1, 0), SCOPE, limit=2)

        class Erasing(WindowEncoder):
            async def embed(self, texts):
                async with AgentMemory.local(path, scope=SCOPE) as memory:
                    await memory.forget(memory_ids=[first], erase=True)
                return await super().embed(texts)

        with pytest.raises(StaleSemanticSource):
            await index.index_events({second: docs[second], first: text}, Erasing())
        assert not await index.search((1, 0), SCOPE, limit=2)
        with index.repository._connection() as db:
            assert not db.execute("SELECT 1 FROM semantic_event_vectors_v1").fetchone()
    asyncio.run(run())


@pytest.mark.parametrize("batch", [None, 32])
def test_truncated_window_blob_rejected(tmp_path, batch):
    async def run():
        index, docs = await stored(tmp_path / "m", ["alpha " * 200], batch)
        await index.index_events(docs, WindowEncoder())
        with index.repository._connection() as db:
            db.execute("UPDATE semantic_event_vectors_v1 SET embedding=substr(embedding,1,17)")
        with pytest.raises(ValueError, match="window vectors"):
            await index.search((1, 0), SCOPE, limit=1)
    asyncio.run(run())


def test_count_header_must_agree_with_source_even_when_blob_length_matches(tmp_path):
    async def run():
        index, docs = await stored(tmp_path / "m", ["alpha " * 200 + "quartz"])
        await index.index_events(docs, WindowEncoder())
        with index.repository._connection() as db:
            db.execute("""UPDATE semantic_event_vectors_v1 SET embedding=
                          CAST(X'01'||substr(embedding,2,16) AS BLOB)""")
        with pytest.raises(ValueError, match="window vectors"):
            await index.search((1, 0), SCOPE, limit=1)
    asyncio.run(run())


def test_legacy_excerpt_and_full_text_conflict_is_visible(tmp_path):
    async def run():
        path = tmp_path / "m"
        index, docs = await stored(path, ["old " * 300 + "quartz"])
        encoder = WindowEncoder()
        await index.index_events(docs, encoder)
        loader = PluginLoader(core_version="0.1.0")
        register_sqlite_lexical_retriever(loader, index.repository)
        loader.register(name="semantic-vector", kind=PluginKind.RETRIEVER,
                        factory=lambda: SemanticRetrieverPlugin(encoder, index))
        try:
            for name in ("scoped-lexical", "semantic-vector"):
                await loader.load(name, PluginKind.RETRIEVER, PluginContext(
                    scope=SCOPE, resource_limits=PluginResourceLimits(), request_id=name,
                ))
            pipeline = AdaptiveRetriever(loader.loaded, TrustedResolver()).as_recall_pipeline(
                needs=RetrievalNeeds(primary="hybrid")
            )
            async with AgentMemory.local(path, scope=SCOPE, recall_pipeline=pipeline) as memory:
                bundle = await memory.recall("quartz")
                assert not bundle.relevant_memories and not bundle.citations
                assert bundle.retrieval_metadata["fusion_conflicts"] == 1
                assert bundle.retrieval_metadata["degraded"]
                assert not bundle.retrieval_metadata["world_negative"]
        finally:
            await loader.close()
    asyncio.run(run())


@pytest.mark.parametrize("batch", [None, 32])
def test_ticket_cannot_displace_live_event_or_be_expanded(tmp_path, batch):
    async def run():
        path = tmp_path / "m"
        index, docs = await stored(path, ["quartz " * 200, "basalt", "quartz"], batch)
        encoder = WindowEncoder()
        await index.index_events(docs, encoder)
        first, second, third = docs
        with index.repository._connection() as db:
            for key in (first, third):
                db.execute("INSERT INTO retention_entries VALUES(?,'ticket',?,?,NULL,'live','{}')",
                           (SCOPE.partition_key(), key, key))
        assert [h.item.id for h in await index.search((1, 0), SCOPE, limit=1)] == [second]
        loader = PluginLoader(core_version="0.1.0")
        index.register_retrievers(loader, encoder)
        try:
            for name in ("scoped-lexical", "semantic-vector"):
                await loader.load(name, PluginKind.RETRIEVER, PluginContext(
                    scope=SCOPE, resource_limits=PluginResourceLimits(), request_id=name,
                ))
            pipeline = AdaptiveRetriever(loader.loaded, TrustedResolver()).as_recall_pipeline(
                needs=RetrievalNeeds(primary="hybrid")
            )
            async with AgentMemory.local(path, scope=SCOPE, recall_pipeline=pipeline) as memory:
                bundle = await memory.recall("quartz")
                assert [m.id for m in bundle.relevant_memories] == [second]
        finally:
            await loader.close()
    asyncio.run(run())
