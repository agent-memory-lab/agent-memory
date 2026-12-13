import asyncio
from dataclasses import dataclass, replace

import pytest
from agent_memory_postgres.semantic import PgVectorBlockMemory
from agent_memory_postgres.vector import VectorHit

from agent_memory.composition import build_local_kernel
from agent_memory.domain import ForgetMode, ForgetResult, MemoryBlock, MemoryEvent, MemoryScope


@dataclass(frozen=True)
class Block:
    id: str
    scope: MemoryScope
    title: str
    content: str
    version: int = 1


class FakeEmbeddings:
    dimensions = 2

    async def embed(self, texts):
        return tuple((1.0, 0.0) for _ in texts)


class FakeIndex:
    dimensions = 2

    def __init__(self):
        self.upserts = []
        self.deleted = []
        self.delete_attempts = []
        self.rows = {}

    async def initialize(self, *, install_extension=False):
        return None

    async def upsert(self, memory_id, scope, embedding, *, model, block_version, block_sha256):
        self.upserts.append((memory_id, scope, tuple(embedding), model))
        self.rows[memory_id] = (scope, tuple(embedding), model, block_version, block_sha256)

    async def search(self, scope, embedding, *, limit, model, require_binding):
        assert tuple(embedding) == (1.0, 0.0)
        assert limit == 6
        assert model == "test-v1"
        assert require_binding
        return (VectorHit("missing", 0.01),) + tuple(
            VectorHit(identity, 0.02, row[3], row[4]) for identity, row in self.rows.items()
        )

    async def delete(self, memory_id, *, scope):
        self.delete_attempts.append((memory_id, scope))
        row = self.rows.get(memory_id)
        if row is not None and row[0] == scope:
            del self.rows[memory_id]
            self.deleted.append((memory_id, scope))


class FakeProvider:
    def __init__(self, block):
        self.block = block
        self.writes = []
        self.forgets = []

    async def write_block(self, block, *, expected_version=0):
        self.writes.append((block, expected_version))
        return block

    async def read_block(self, scope, block_id):
        if scope == self.block.scope and block_id == self.block.id:
            return self.block
        return None

    async def forget_block(self, scope, block_id, *, mode):
        self.forgets.append((scope, block_id, mode))
        return ForgetResult(0, 0, 1, mode)


def test_pgvector_block_sidecar_indexes_and_rechecks_provider_visibility():
    async def scenario():
        scope = MemoryScope(tenant_id="test", session_id="one")
        block = Block("block-1", scope, "Deployment", "Use blue-green releases.")
        provider = FakeProvider(block)
        index = FakeIndex()
        sidecar = PgVectorBlockMemory(provider, index, FakeEmbeddings(), model="test-v1")

        saved = await sidecar.write_block(block)
        assert saved == block
        assert index.upserts == [("block-1", scope, (1.0, 0.0), "test-v1")]
        assert index.rows[block.id][3] == 1
        assert len(index.rows[block.id][4]) == 64
        assert block.content not in repr(index.rows)

        assert await sidecar.search(scope, "release plan", limit=2) == (block,)
        assert await sidecar.forget_block(scope, block.id) == ForgetResult(
            0, 0, 1, ForgetMode.ARCHIVE
        )
        assert index.deleted == [("block-1", scope)]

    asyncio.run(scenario())


def test_sidecar_rechecks_version_content_and_owner_on_every_hit():
    async def scenario():
        scope = MemoryScope("tenant", session_id="session")
        block = Block("block", scope, "Title\nline", "Body")
        provider, index = FakeProvider(block), FakeIndex()
        sidecar = PgVectorBlockMemory(provider, index, FakeEmbeddings(), model="test-v1")
        await sidecar.index_block(block)
        saved = index.rows[block.id]
        for changed in (
            replace(block, version=2),
            replace(block, content="Changed"),
            replace(block, title="Title", content="line\nBody"),
            replace(block, scope=MemoryScope("tenant")),
        ):
            provider.block = changed
            assert await sidecar.search(changed.scope, "query", limit=2) == ()
            with pytest.raises(ValueError, match="no longer current"):
                await sidecar.index_block(block)
            assert index.rows[block.id] == saved
        provider.block = block
        index.rows[block.id] = (*saved[:3], None, None)
        assert await sidecar.search(scope, "query", limit=2) == ()
        assert await sidecar.reindex([block]) == 1
        assert index.rows[block.id] == saved
        assert await sidecar.search(scope, "query", limit=2) == (block,)

    asyncio.run(scenario())


def test_sidecar_rejects_late_embedding_after_primary_replacement():
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()

        class SlowEmbeddings(FakeEmbeddings):
            async def embed(self, texts):
                started.set()
                await release.wait()
                return await super().embed(texts)

        scope = MemoryScope("tenant")
        initial = Block("block", scope, "Title", "First")
        provider, index = FakeProvider(initial), FakeIndex()
        slow = PgVectorBlockMemory(provider, index, SlowEmbeddings(), model="test-v1")
        fast = PgVectorBlockMemory(provider, index, FakeEmbeddings(), model="test-v1")
        pending = asyncio.create_task(slow.index_block(initial))
        try:
            await asyncio.wait_for(started.wait(), 5)
            provider.block = replace(initial, content="Second", version=2)
            await fast.index_block(provider.block)
        finally:
            release.set()
        with pytest.raises(ValueError, match="no longer current"):
            await asyncio.wait_for(pending, 5)
        assert len(index.upserts) == 1 and index.rows[initial.id][3] == 2
        assert await fast.search(scope, "query", limit=2) == (provider.block,)

    asyncio.run(scenario())


def test_sidecar_stale_hit_after_direct_primary_edit_requires_reindex(tmp_path):
    async def scenario():
        provider = build_local_kernel(tmp_path / "memory.db")
        await provider.initialize()
        try:
            scope = MemoryScope("tenant", user_id="owner")
            event = MemoryEvent(scope=scope, event_type="user.message", content="Stored note.")
            await provider.ingest_event(event)
            sidecar = PgVectorBlockMemory(provider, FakeIndex(), FakeEmbeddings(), model="test-v1")
            first = await sidecar.write_block(
                MemoryBlock(scope=scope, title="Note", content="First", event_ids=(event.id,))
            )
            assert await sidecar.search(scope, "note", limit=2) == (first,)
            second = await provider.write_block(
                replace(first, content="Revised"), expected_version=first.version
            )
            assert second.version == first.version + 1
            assert await sidecar.search(scope, "note", limit=2) == ()
            with pytest.raises(ValueError, match="no longer current"):
                await sidecar.reindex([first])
            assert await sidecar.reindex([second]) == 1
            assert await sidecar.search(scope, "note", limit=2) == (second,)
        finally:
            await provider.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", list(ForgetMode))
def test_pgvector_sidecar_only_deletes_vectors_after_authorized_primary_forget(tmp_path, mode):
    async def scenario():
        provider = build_local_kernel(tmp_path / "memory.db")
        await provider.initialize()
        try:
            scope = MemoryScope(
                tenant_id="owner",
                user_id="user",
                agent_id="agent",
                workspace_id="workspace",
                session_id="session",
            )
            event = MemoryEvent(scope=scope, event_type="user.message", content="Keep my note.")
            await provider.ingest_event(event)
            index = FakeIndex()
            sidecar = PgVectorBlockMemory(provider, index, FakeEmbeddings(), model="test-v1")
            block = await sidecar.write_block(
                MemoryBlock(
                    scope=scope,
                    title="Note",
                    content=event.content,
                    event_ids=(event.id,),
                )
            )
            for field in (
                "tenant_id",
                "namespace",
                "user_id",
                "agent_id",
                "workspace_id",
                "session_id",
            ):
                other = replace(scope, **{field: "other"})
                result = await sidecar.forget_block(other, block.id, mode=mode)
                assert result.affected_artifacts == 0
                assert await provider.read_block(scope, block.id) is not None
                assert index.deleted == []
                assert index.rows[block.id][0] == scope
            assert (await sidecar.forget_block(scope, "missing", mode=mode)).affected_artifacts == 0
            assert index.deleted == []
            assert (await sidecar.forget_block(scope, block.id, mode=mode)).affected_artifacts == 1
            assert index.deleted == [(block.id, scope)]
            assert await provider.read_block(scope, block.id) is None
        finally:
            await provider.close()

    asyncio.run(scenario())


def test_pgvector_sidecar_does_not_delete_on_primary_failure():
    class FailingProvider:
        async def forget_block(self, scope, block_id, *, mode):
            raise RuntimeError("primary unavailable")

    async def scenario():
        index = FakeIndex()
        sidecar = PgVectorBlockMemory(FailingProvider(), index, FakeEmbeddings(), model="test-v1")
        with pytest.raises(RuntimeError, match="primary unavailable"):
            await sidecar.forget_block(MemoryScope("tenant"), "block")
        assert index.deleted == []
        assert index.delete_attempts == []

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", list(ForgetMode))
def test_pgvector_sidecar_retries_interrupted_cleanup_after_restart(tmp_path, mode):
    class InitiallyFailingIndex(FakeIndex):
        fail_next = True

        async def delete(self, memory_id, *, scope):
            if self.fail_next:
                self.fail_next = False
                raise RuntimeError("vector storage temporarily unavailable")
            await super().delete(memory_id, scope=scope)

    async def scenario():
        path = tmp_path / "memory.db"
        scope = MemoryScope("tenant", user_id="owner", session_id="session")
        index = InitiallyFailingIndex()
        provider = build_local_kernel(path)
        await provider.initialize()
        try:
            event = MemoryEvent(scope=scope, event_type="user.message", content="Keep my note.")
            await provider.ingest_event(event)
            sidecar = PgVectorBlockMemory(provider, index, FakeEmbeddings(), model="test-v1")
            block = await sidecar.write_block(
                MemoryBlock(
                    scope=scope,
                    title="Note",
                    content=event.content,
                    event_ids=(event.id,),
                )
            )
            with pytest.raises(RuntimeError, match="temporarily unavailable"):
                await sidecar.forget_block(scope, block.id, mode=mode)
            assert await provider.read_block(scope, block.id) is None
            assert block.id in index.rows
        finally:
            await provider.close()

        # The primary deletion committed, but the index is a separate durable store.
        # A new provider/sidecar must finish cleanup without local retry state.
        provider = build_local_kernel(path)
        await provider.initialize()
        try:
            sidecar = PgVectorBlockMemory(provider, index, FakeEmbeddings(), model="test-v1")
            other = replace(scope, tenant_id="other")
            assert (await sidecar.forget_block(other, block.id, mode=mode)).affected_artifacts == 0
            assert block.id in index.rows
            result = await sidecar.forget_block(scope, block.id, mode=mode)
            assert result.affected_artifacts == 0
            assert block.id not in index.rows
            assert index.deleted == [(block.id, scope)]
            assert (await sidecar.forget_block(scope, block.id, mode=mode)).affected_artifacts == 0
            assert index.deleted == [(block.id, scope)]
        finally:
            await provider.close()

    asyncio.run(scenario())


def test_pgvector_sidecar_preserves_visible_block_on_ineffective_primary_forget():
    class RefusingProvider(FakeProvider):
        async def forget_block(self, scope, block_id, *, mode):
            return ForgetResult(0, 0, 0, mode)

    async def scenario():
        scope = MemoryScope("tenant")
        block = Block("block", scope, "Note", "Keep my note.")
        index = FakeIndex()
        sidecar = PgVectorBlockMemory(
            RefusingProvider(block), index, FakeEmbeddings(), model="test-v1"
        )
        await sidecar.write_block(block)
        result = await sidecar.forget_block(scope, block.id)
        assert result.affected_artifacts == 0
        assert index.delete_attempts == []
        assert block.id in index.rows

    asyncio.run(scenario())
