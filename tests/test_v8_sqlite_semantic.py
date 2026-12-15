"""Exact event vectors, tested with a local deterministic document/query encoder."""
import asyncio
from dataclasses import replace

import pytest
from test_governed_recall_integration import TrustedResolver

from agent_memory import (
    AgentMemory, MemoryScope, PluginContext, PluginKind, PluginLoader, PluginResourceLimits,
)
from agent_memory.domain import MemoryQuery
from agent_memory.operations import sqlite_restore_state
from agent_memory.operations.retention import RetentionError
from agent_memory.retrieval.adaptive import AdaptiveRetriever, RetrievalNeeds
from agent_memory.retrieval.retriever_plugin import register_sqlite_lexical_retriever
from agent_memory.retrieval.semantic import (
    SemanticIndexState, SemanticRetrieverPlugin, SemanticVectorSpec, VectorNormalization,
)
from agent_memory.retrieval.sqlite_semantic import SQLiteSemanticIndex, StaleSemanticSource
from agent_memory.sqlite import SQLiteMemoryRepository

SCOPE = MemoryScope("alice", session_id="one")
SPEC = SemanticVectorSpec("local", "fixture", 2, VectorNormalization.L2, "v1")
TEXT = "The automobile runs on electricity."
OTHER = "The forecast says rain."


class Encoder:
    def vector_spec(self):
        return SPEC

    async def embed(self, texts):
        return [(1, 0) if t == TEXT else (0, 1) for t in texts]

    async def embed_query(self, text):
        return (1, 0)


async def setup(db):
    repo = SQLiteMemoryRepository(db)
    async with AgentMemory.local(db, scope=SCOPE) as memory:
        docs = {(await memory.observe(t)).event_id: t for t in (TEXT, OTHER)}
    index = SQLiteSemanticIndex(repo, SCOPE, SPEC, "g1")
    assert (await index.describe()).state is SemanticIndexState.UNAVAILABLE
    await index.initialize()
    return index, docs


@pytest.mark.parametrize("batch_size", [None, 32])
def test_restart_independent_hybrid_recall_deduplication_and_native_erasure(tmp_path, batch_size):
    async def run():
        db = tmp_path / "memory.db"
        index, docs = await setup(db)
        enc = Encoder()
        assert await index.index_events(docs, enc) == 2
        first = next(iter(docs))
        repo = SQLiteMemoryRepository(db)
        fresh = SQLiteSemanticIndex(repo, SCOPE, SPEC, "g1", vector_batch_size=batch_size)
        assert (await fresh.describe()).state is SemanticIndexState.READY
        assert (await fresh.search((2, 0), SCOPE, limit=1))[0].item.id == first
        loader = PluginLoader(core_version="0.1.0")
        register_sqlite_lexical_retriever(loader, repo)
        loader.register(name="semantic-vector", kind=PluginKind.RETRIEVER,
                        factory=lambda: SemanticRetrieverPlugin(enc, fresh))
        try:
            for name in ("scoped-lexical", "semantic-vector"):
                await loader.load(name, PluginKind.RETRIEVER, PluginContext(
                    scope=SCOPE, resource_limits=PluginResourceLimits(), request_id=name,
                ))
            adaptive = AdaptiveRetriever(loader.loaded, TrustedResolver())
            for mode in ("lexical", "hybrid"):
                pipeline = adaptive.as_recall_pipeline(needs=RetrievalNeeds(primary=mode))
                async with AgentMemory.local(db, scope=SCOPE, recall_pipeline=pipeline) as memory:
                    bundle = await memory.recall("car", limit=1)
                    if mode == "lexical":
                        assert not bundle.relevant_memories
                        continue
                    assert [m.id for m in bundle.relevant_memories] == [first]
                    assert bundle.citations[0].source_event_ids == (first,)
                    assert bundle.retrieval_metadata["delivery_guard"]["status"] == "validated"
                    both = await memory.recall("automobile")
                    assert sum(m.id == first for m in both.relevant_memories) == 1
                    with repo._connection() as conn:
                        conn.execute("DROP TRIGGER semantic_event_DELETE_v1")
                    fallback = await memory.recall("automobile")
                    assert [i.id for i in fallback.relevant_memories] == [first]
                    assert fallback.retrieval_metadata["degraded"]
                    assert fallback.retrieval_metadata["coverage"] == "partial"
                    assert not fallback.retrieval_metadata["world_negative"]
                    await fresh.initialize()
                    query = MemoryQuery(SCOPE, "car", limit=1)
                    selected = await pipeline.retrieve(query, ())
                    assert selected.relevant_memories[0].id == first
                    await memory.forget(memory_ids=[first], erase=True)
                    guarded = await memory._provider.guard_pipeline_delivery(query, selected)
                    assert not guarded.relevant_memories and not guarded.citations
                    after = await memory.recall("car")
                    assert first not in [m.id for m in after.relevant_memories]
                    assert all(first not in c.source_event_ids for c in after.citations)
        finally:
            await loader.close()

    asyncio.run(run())


@pytest.mark.parametrize("action", ["archive", "erase", "clear", "invalidate", "replace", "rollback"])
def test_pending_batch_cannot_resurrect_erased_or_superseded_events(tmp_path, action):
    async def run():
        db = tmp_path / "memory.db"
        index, docs = await setup(db)
        first, second = docs
        await index.index_events(docs, Encoder())
        entered, resume = asyncio.Event(), asyncio.Event()

        class Slow(Encoder):
            async def embed(self, texts):
                entered.set()
                await resume.wait()
                return [(0, -1)] * len(texts)

        pending = asyncio.create_task(index.index_events({second: OTHER, first: TEXT}, Slow()))
        await asyncio.wait_for(entered.wait(), timeout=5)
        if action == "replace":
            await index.index_events({first: TEXT}, Encoder())
        elif action == "invalidate":
            await index.invalidate([first])
        elif action == "clear":
            await index.clear()
        elif action == "rollback":
            with index.repository._connection() as conn:
                conn.execute("DELETE FROM events WHERE id=?", (first,))
                conn.rollback()
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        else:
            async with AgentMemory.local(db, scope=SCOPE) as memory:
                await memory.forget(memory_ids=[first], erase=action == "erase")
        resume.set()
        if action != "rollback":
            with pytest.raises(StaleSemanticSource):
                await pending
        with index.repository._connection() as conn:
            rows = conn.execute(
                "SELECT event_id,reservation FROM semantic_event_vectors_v1"
            ).fetchall()
        expected = {first, second} if action in {"replace", "rollback"} else {second}
        if action == "clear":
            expected.clear()
        assert {tuple(row) for row in rows} == {(key, None) for key in expected}
        results = await index.search((0, 1), SCOPE, limit=2)
        if expected:
            assert results[0].item.id == second and results[0].score == 1
        else:
            assert not results

    asyncio.run(run())


def test_scope_model_generation_and_restore_fences(tmp_path):
    async def run():
        db = tmp_path / "memory.db"
        index, docs = await setup(db)
        await index.index_events(docs, Encoder())
        for scope in (replace(SCOPE, session_id="two"), MemoryScope("other")):
            with pytest.raises(ValueError, match="scope"):
                await index.search((1, 0), scope, limit=1)
            other = replace(index, scope=scope)
            assert not await other.search((1, 0), scope, limit=1)
            with pytest.raises(StaleSemanticSource):
                await other.index_events(docs, Encoder())
        for other in (replace(index, index_version="g2"),
                      replace(index, spec=replace(SPEC, model="changed")),
                      replace(index, spec=replace(SPEC, embedding_version="v2"))):
            assert not await other.search((1, 0), SCOPE, limit=1)
        g2 = replace(index, index_version="g2")
        await g2.index_events(docs, Encoder())
        await index.clear()
        assert len(await g2.search((1, 1), SCOPE, limit=2)) == 2
        with index.repository._connection() as conn:
            sqlite_restore_state.begin(conn, "fresh")
        with pytest.raises(RetentionError):
            await g2.search((1, 0), SCOPE, limit=1)
        with pytest.raises(RetentionError):
            await replace(g2, restore_generation="fresh").index_events(docs, Encoder())

    asyncio.run(run())


def test_bad_batch_is_atomic_and_invalid_sources_never_reach_encoder(tmp_path):
    async def run():
        index, docs = await setup(tmp_path / "memory.db")
        calls = []

        class Bad(Encoder):
            async def embed(self, texts):
                calls.append(texts)
                return [(1, 0), (0, 0)]

        with pytest.raises(StaleSemanticSource):
            await index.index_events({next(iter(docs)): "modified"}, Bad())
        assert not calls
        from agent_memory.extensions.registry import PluginError
        with pytest.raises(PluginError):
            await index.index_events(docs, Bad())
        assert len(calls) == 1
        assert not await index.search((1, 1), SCOPE, limit=2)
        with index.repository._connection() as db:
            assert not db.execute("SELECT * FROM semantic_event_vectors_v1").fetchall()
        with pytest.raises(ValueError, match="single-span"):
            await index.index_events({"missing": "t"*1025}, Bad())

    asyncio.run(run())


def test_routed_prefixes_are_authorized_counted_and_generation_bound(tmp_path):
    from test_v8_model_execution import binding, request
    from agent_memory.model_execution import ModelRuntime
    from agent_memory.model_routing import ModelRouter

    async def run():
        inputs, sent = [], []

        class Port:
            dimensions = 2

            async def embed(self, texts):
                sent.append(texts)
                return [(1, 0) if s in ("q:car", "d:" + TEXT) else (0, 1) for s in texts]

        allowed = True

        async def authorize(deployment, route, args):
            assert inputs[-1] == args[0]
            return allowed

        def count(deployment, args):
            inputs.append(args[0])
            return sum(map(len, args[0]))

        runtime = ModelRuntime(ModelRouter([binding("embedding", Port())]),
                               authorize=authorize, count_input=count)
        route = request("embedding", batch_size=2)
        encoder = runtime.bind_semantic(route, SPEC, query_prefix="q:", document_prefix="d:")
        raw, docs = await setup(tmp_path / "routed.db")
        index = replace(raw, spec=encoder.vector_spec())
        await index.index_events(docs, encoder)
        query = await encoder.embed_query("car")
        assert (await index.search(query, SCOPE, limit=1))[0].item.text == TEXT
        assert sent == [("d:" + TEXT, "d:" + OTHER), ("q:car",)]
        changed = runtime.bind_semantic(route, SPEC, query_prefix="ask:", document_prefix="d:")
        assert not await replace(index, spec=changed.vector_spec()).search(query, SCOPE, limit=2)
        with pytest.raises(ValueError, match="compatible"):
            await index.index_events(docs, changed)
        with pytest.raises(ValueError, match="dimension"):
            runtime.bind_semantic(route, replace(SPEC, dimension=4))
        allowed = False
        with pytest.raises(PermissionError):
            await index.index_events(docs, encoder)
        with pytest.raises(PermissionError):
            await encoder.embed_query("car")
        assert len(sent) == 2
        assert [r.outcome for r in runtime.receipts] == [
            "completed", "completed", "rejected", "rejected"
        ]

    asyncio.run(run())


def test_reject_protected_event_and_unready_index(tmp_path):
    from agent_memory.domain import MemoryEvent

    async def run():
        index, docs = await setup(tmp_path / "protected.db")
        repo = index.repository
        with repo._connection() as db:
            db.execute("DROP TRIGGER semantic_event_UPDATE_v1")
        assert (await index.describe()).state is SemanticIndexState.UNAVAILABLE
        with pytest.raises(RuntimeError, match="unavailable"):
            await index.search((1, 0), SCOPE, limit=1)
        with pytest.raises(RuntimeError, match="unavailable"):
            await index.index_events(docs, Encoder())
        await index.initialize()
        async with repo.unit_of_work() as uow:
            await uow.append_event(MemoryEvent(SCOPE, "memory.atom", TEXT, id="protected"))
        with pytest.raises(StaleSemanticSource):
            await index.index_events({"protected": TEXT}, Encoder())
        await index.index_events(docs, Encoder())
        with repo._connection() as db:
            db.execute("UPDATE events SET content=? WHERE id=?", ("replacement", next(iter(docs))))
        assert [m.item.text for m in await index.search((1, 0), SCOPE, limit=2)] == [OTHER]

    asyncio.run(run())


def test_queued_scans_cancel_cleanly_and_recheck_current_sources(tmp_path, monkeypatch):
    import threading

    async def run():
        index, docs = await setup(tmp_path / "queue.db")
        await index.index_events(docs, Encoder())
        entered, resume = threading.Event(), threading.Event()
        original = SQLiteSemanticIndex._search
        calls = []

        def delayed(self, query, limit, stop):
            calls.append(query)
            if len(calls) == 1:
                entered.set()
                assert resume.wait(10)
            return original(self, query, limit, stop)

        monkeypatch.setattr(SQLiteSemanticIndex, "_search", delayed)
        first = asyncio.create_task(index.search((1, 0), SCOPE, limit=1))
        assert await asyncio.to_thread(entered.wait, 5)
        try:
            cancelled = asyncio.create_task(index.search((1, 0), SCOPE, limit=1))
            queued = asyncio.create_task(index.search((1, 0), SCOPE, limit=1))
            await asyncio.sleep(0)
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
            await index.invalidate([next(iter(docs))])
            assert len(calls) == 1
        finally:
            resume.set()
        assert (await first)[0].item.text == OTHER
        assert (await queued)[0].item.text == OTHER
        assert len(calls) == 2

    asyncio.run(run())
