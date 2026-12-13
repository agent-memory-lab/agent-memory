import asyncio
import os
from contextlib import asynccontextmanager
from dataclasses import replace
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import pytest
from agent_memory_postgres.semantic import PgVectorBlockMemory
from agent_memory_postgres.vector import PgVectorIndex, VectorHit
from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from agent_memory.composition import build_local_kernel
from agent_memory.domain import ForgetMode, MemoryBlock, MemoryEvent, MemoryScope


class RecordingConnection:
    def __init__(self, rowcount=1):
        self.rowcount = rowcount
        self.calls = []
        self.rows = []

    async def execute(self, statement, parameters):
        self.calls.append((statement, parameters))
        return self

    async def fetchall(self):
        return self.rows


class RecordingPool:
    def __init__(self, rowcount=1):
        self.recording = RecordingConnection(rowcount)

    @asynccontextmanager
    async def connection(self):
        yield self.recording


def test_vector_delete_requires_exact_scope():
    async def scenario():
        pool = RecordingPool()
        index = PgVectorIndex(pool, 8)
        scope = MemoryScope("tenant", user_id="user", session_id="session")
        with pytest.raises(TypeError):
            await index.delete("block")
        assert pool.recording.calls == []
        await index.delete("block", scope=scope)
        statement, parameters = pool.recording.calls[0]
        assert "WHERE memory_id = %s AND partition_key = %s" in statement
        assert parameters == ("block", scope.partition_key())

    asyncio.run(scenario())


def test_vector_upsert_rejects_existing_identity_outside_scope():
    async def scenario():
        pool = RecordingPool(rowcount=0)
        index = PgVectorIndex(pool, 8)
        with pytest.raises(ValueError, match="outside the authorized scope"):
            await index.upsert("block", MemoryScope("other"), (1.0,) * 8, model="model")
        statement, _ = pool.recording.calls[0]
        assert "WHERE agent_memory_vectors.partition_key = excluded.partition_key" in statement
        assert "partition_key = excluded.partition_key," not in statement
        assert "tenant_id = excluded.tenant_id" not in statement

    asyncio.run(scenario())


def test_vector_model_filter_is_bound_with_scope_before_ranking():
    async def scenario():
        pool = RecordingPool()
        index = PgVectorIndex(pool, 8)
        scope = MemoryScope("tenant", user_id="user", session_id="session")
        model = "publisher's model/v2"
        vector = (1.0,) * 8
        assert await index.search(scope, vector, model=model, limit=1) == ()
        statement, params = pool.recording.calls[0]
        where = statement.split("WHERE", 1)[1].split("ORDER BY", 1)[0]
        assert "model = %s" in where and model not in statement
        assert "tenant_id = %s" in where and "namespace = %s" in where
        assert "session_id IS NULL OR session_id = %s" in where
        assert params[1:-2] == ("tenant", scope.namespace, "user", None, None, "session", model)
        assert params[0] == params[-2] and params[-1] == 1
        await index.search(scope, vector, limit=1)
        unfiltered, unfiltered_params = pool.recording.calls[1]
        assert "model = %s" not in unfiltered
        assert unfiltered_params == params[:-3] + params[-2:]

    asyncio.run(scenario())


@pytest.mark.parametrize("model", ["", "   "])
def test_vector_blank_model_refused_before_database_access(model):
    async def scenario():
        pool = RecordingPool()
        index = PgVectorIndex(pool, 8)
        scope = MemoryScope("tenant")
        with pytest.raises(ValueError, match="model is required"):
            await index.search(scope, (1.0,) * 8, model=model, limit=1)
        with pytest.raises(ValueError, match="model is required"):
            await index.upsert("block", scope, (1.0,) * 8, model=model)
        assert pool.recording.calls == []

    asyncio.run(scenario())


def test_vector_write_and_read_bind_one_revision_without_changing_unbound_calls():
    async def scenario():
        pool = RecordingPool()
        index = PgVectorIndex(pool, 8)
        scope = MemoryScope("tenant")
        vector = (1.0,) * 8
        digest = "b" * 64
        await index.upsert("id", scope, vector, model="model", block_version=2, block_sha256=digest)
        statement, params = pool.recording.calls[0]
        assert "agent_memory_vectors.block_version < excluded.block_version" in statement
        assert "agent_memory_vectors.block_sha256 = excluded.block_sha256" in statement
        assert params[-2:] == (2, digest)
        pool.recording.rows = [{
            "memory_id": "id", "distance": 0.0, "block_version": 2, "block_sha256": digest,
        }]
        hits = await index.search(scope, vector, model="model", require_binding=True, limit=1)
        assert hits == (VectorHit("id", 0.0, 2, digest),)
        assert "block_version IS NOT NULL" in pool.recording.calls[1][0]
        assert "block_sha256 IS NOT NULL" in pool.recording.calls[1][0]
        await index.upsert("legacy", scope, vector, model="model")
        assert pool.recording.calls[2][1][-2:] == (None, None)
        pool.recording.rowcount = 0
        with pytest.raises(ValueError, match="block revision"):
            await index.upsert(
                "id", scope, vector, model="model", block_version=1, block_sha256="a" * 64
            )

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "version,digest",
    [(1, None), (None, "a" * 64), (0, "a" * 64), (True, "a" * 64), (1, "not-a-digest")],
)
def test_vector_incomplete_or_invalid_binding_is_refused(version, digest):
    async def scenario():
        pool = RecordingPool()
        index = PgVectorIndex(pool, 8)
        with pytest.raises(ValueError, match="block version"):
            await index.upsert(
                "id", MemoryScope("tenant"), (1.0,) * 8, model="m",
                block_version=version, block_sha256=digest,
            )
        assert pool.recording.calls == []

    asyncio.run(scenario())


async def _assert_vector_upgrade_and_late_writes(pool, index, scope, first, changed):
    # Recreate the pre-binding layout inside this test's disposable schema.
    await index.upsert("legacy", scope, first, model="m")
    async with pool.connection() as connection:
        await connection.execute(
            "ALTER TABLE agent_memory_vectors DROP COLUMN block_version, DROP COLUMN block_sha256"
        )
    await index.initialize()
    await index.initialize()
    assert await index.search(scope, first, limit=1) == (VectorHit("legacy", 0.0),)
    assert await index.search(scope, first, model="m", require_binding=True, limit=1) == ()
    newer = dict(model="m", block_version=2, block_sha256="b" * 64)
    await index.upsert("legacy", scope, changed, **newer)
    await index.upsert("legacy", scope, changed, **newer)
    for rejected in (
        dict(model="m", block_version=1, block_sha256="a" * 64),
        dict(model="m", block_version=2, block_sha256="c" * 64),
        dict(model="m"),
    ):
        with pytest.raises(ValueError, match="block revision"):
            await index.upsert("legacy", scope, first, **rejected)
    assert await index.search(scope, changed, model="m", require_binding=True, limit=1) == (
        VectorHit("legacy", 0.0, 2, "b" * 64),
    )
    await index.upsert("legacy", scope, first, model="m", block_version=3, block_sha256="d" * 64)
    assert await index.search(scope, first, limit=1) == (VectorHit("legacy", 0.0, 3, "d" * 64),)
    await index.delete("legacy", scope=scope)


async def _assert_concurrent_publish(index, scope, first, changed):
    # Independent transactions may start in either order. The committed version
    # must be the maximum, and no writer can downgrade a bound row.
    async def publish(version, vector):
        await index.upsert(
            "race", scope, vector, model="m",
            block_version=version, block_sha256=str(version) * 64,
        )

    old, new = await asyncio.gather(
        publish(1, first), publish(2, changed), return_exceptions=True,
    )
    assert new is None
    assert old is None or (isinstance(old, ValueError) and "block revision" in str(old))
    assert await index.search(scope, changed, limit=1, model="m", require_binding=True) == (
        VectorHit("race", 0.0, 2, "2" * 64),
    )
    await index.delete("race", scope=scope)


async def _assert_model_isolation(index, scope, query):
    # A closer vector from another model and a sibling session must not take the only slot.
    sibling = replace(scope, session_id="sibling")
    await index.upsert("other-model", scope, query, model="other")
    await index.upsert("sibling", sibling, query, model="original")
    hits = await index.search(scope, query, model="original", limit=1)
    assert [hit.memory_id for hit in hits] == ["block"]
    assert hits[0].distance == pytest.approx(1.0)
    hits = await index.search(scope, query, model="other", limit=1)
    assert [hit.memory_id for hit in hits] == ["other-model"]
    assert await index.search(scope, query, model="unknown", limit=1) == ()
    await index.delete("other-model", scope=scope)
    await index.delete("sibling", scope=sibling)


async def _assert_sidecar_retry(pool, path, scope, mode):
    class Embeddings:
        dimensions = 8

        async def embed(self, texts):
            return tuple((1.0,) * 8 for _ in texts)

    class InitiallyFailingIndex(PgVectorIndex):
        async def delete(self, memory_id, *, scope):
            raise RuntimeError("vector cleanup interrupted")

    provider = build_local_kernel(path)
    await provider.initialize()
    try:
        event = MemoryEvent(scope=scope, event_type="user.message", content="Saved note.")
        await provider.ingest_event(event)
        sidecar = PgVectorBlockMemory(
            provider,
            InitiallyFailingIndex(pool, 8),
            Embeddings(),
            model="test",
        )
        block = await sidecar.write_block(
            MemoryBlock(
                scope=scope,
                title="Note",
                content=event.content,
                event_ids=(event.id,),
            )
        )
        with pytest.raises(RuntimeError, match="cleanup interrupted"):
            await sidecar.forget_block(scope, block.id, mode=mode)
        assert await provider.read_block(scope, block.id) is None
    finally:
        await provider.close()

    provider = build_local_kernel(path)
    await provider.initialize()
    try:
        index = PgVectorIndex(pool, 8)
        sidecar = PgVectorBlockMemory(provider, index, Embeddings(), model="test")
        other = replace(scope, tenant_id="other")
        assert (await sidecar.forget_block(other, block.id, mode=mode)).affected_artifacts == 0
        assert (await index.search(scope, (1.0,) * 8, limit=8))[0].memory_id == block.id
        assert (await sidecar.forget_block(scope, block.id, mode=mode)).affected_artifacts == 0
        assert await index.search(scope, (1.0,) * 8, limit=8) == ()
        assert (await sidecar.forget_block(scope, block.id, mode=mode)).affected_artifacts == 0
    finally:
        await provider.close()


def test_live_pgvector_mutations_preserve_other_scopes(tmp_path):
    async def scenario():
        dsn = os.getenv("AGENT_MEMORY_TEST_POSTGRES_DSN", "").strip()
        if not dsn:
            pytest.skip("AGENT_MEMORY_TEST_POSTGRES_DSN is not configured")
        parsed = urlsplit(dsn)
        if (
            parsed.scheme not in {"postgres", "postgresql"}
            or "test" not in unquote(parsed.path).casefold()
        ):
            pytest.fail("AGENT_MEMORY_TEST_POSTGRES_DSN must name a disposable test database")
        schema = f"vector_{uuid4().hex}"
        async with await AsyncConnection.connect(dsn, autocommit=True) as connection:
            cursor = await connection.execute(
                "SELECT 1 FROM pg_available_extensions WHERE name = 'vector'"
            )
            if await cursor.fetchone() is None:
                pytest.skip("the disposable PostgreSQL server does not provide pgvector")
            await connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
            await connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                async with AsyncConnectionPool(
                    dsn,
                    kwargs={"row_factory": dict_row, "options": f"-csearch_path={schema},public"},
                    min_size=1,
                    max_size=2,
                    open=False,
                ) as pool:
                    index = PgVectorIndex(pool, 8)
                    await index.initialize()
                    scope = MemoryScope(
                        "tenant",
                        user_id="user",
                        agent_id="agent",
                        workspace_id="workspace",
                        session_id="session",
                    )
                    first = (1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
                    changed = (0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
                    await _assert_vector_upgrade_and_late_writes(pool, index, scope, first, changed)
                    await _assert_concurrent_publish(index, scope, first, changed)
                    await index.upsert("block", scope, first, model="original")
                    await _assert_model_isolation(index, scope, changed)
                    others = [
                        replace(scope, **{field: "other"})
                        for field in (
                            "tenant_id",
                            "namespace",
                            "user_id",
                            "agent_id",
                            "workspace_id",
                            "session_id",
                        )
                    ]
                    others.extend((replace(scope, session_id=None), MemoryScope("tenant")))
                    for other in others:
                        await index.delete("block", scope=other)
                        with pytest.raises(ValueError, match="outside the authorized scope"):
                            await index.upsert("block", other, changed, model="unauthorized")
                        hits = await index.search(scope, first, limit=8)
                        assert len(hits) == 1 and hits[0].memory_id == "block"
                        assert hits[0].distance == pytest.approx(0.0)
                    await index.upsert("block", scope, changed, model="updated")
                    assert await index.search(scope, first, model="original", limit=1) == ()
                    assert (await index.search(scope, changed, limit=8))[
                        0
                    ].distance == pytest.approx(0.0)
                    await index.delete("block", scope=scope)
                    assert await index.search(scope, changed, limit=8) == ()
                    for mode in ForgetMode:
                        await _assert_sidecar_retry(
                            pool,
                            tmp_path / f"primary-{mode}.db",
                            scope,
                            mode,
                        )
            finally:
                await connection.execute(
                    sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema))
                )

    asyncio.run(scenario())
