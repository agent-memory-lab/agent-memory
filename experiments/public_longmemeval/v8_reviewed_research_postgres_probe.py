"""Live test only: a scoped PostgreSQL fixture for the two-wave host probe.

Use an isolated test DSN. The package has a native single-bundle delivery
guard, not a PostgreSQL research backend. Import one fresh exported snapshot
into each unmodified native guard transaction per wave or final validation.
Never reuse that snapshot between calls, merge bundles, or mint receipts.
"""
from contextlib import asynccontextmanager
from dataclasses import replace
import os
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit
from uuid import uuid4

from agent_memory import AgentMemory, MemoryScope
from agent_memory.retrieval.evidence_research_contracts import FinalizedEvidence, RetrievalBatch
from . import v8_reviewed_research_loop_probe as probe


_REPEATABLE = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"


class _GuardConnection:
    """Insert SET TRANSACTION SNAPSHOT immediately after native isolation setup."""

    def __init__(self, connection, snapshot):
        self.connection = connection
        self.snapshot = snapshot

    def transaction(self):
        return self.connection.transaction()

    async def execute(self, statement, *args, **kwargs):
        from psycopg import sql
        if self.snapshot is not None:
            if statement != _REPEATABLE:
                raise ValueError("unexpected PostgreSQL delivery guard prologue")
            cursor = await self.connection.execute(statement, *args, **kwargs)
            await self.connection.execute(
                sql.SQL("SET TRANSACTION SNAPSHOT {}").format(sql.Literal(self.snapshot))
            )
            self.snapshot = None
            return cursor
        return await self.connection.execute(statement, *args, **kwargs)


class _GuardPool:
    def __init__(self, pool, snapshot):
        self.pool = pool
        self.snapshot = snapshot

    @asynccontextmanager
    async def connection(self):
        async with self.pool.connection() as conn:
            guard = _GuardConnection(conn, self.snapshot)
            yield guard
            if guard.snapshot is not None:
                raise ValueError("native delivery did not import the shared snapshot")


class _PostgresFixture:
    guard_reader_input = True

    def __init__(self, memory):
        self.kernel = memory.provider
        self.bound_scope = memory.scope

    async def search(self, contract, requirement, route, allowance):
        query = contract.query
        if (query.scope != self.bound_scope or route != "native" or query.include_current_state
                or query.valid_at is not None or query.known_at is not None):
            raise ValueError("current native fixture only")
        return RetrievalBatch(await self.kernel.retrieve(replace(
            query, text=requirement.search_text if requirement else query.text,
            request_id=allowance.call_id, run_id=query.run_id or query.request_id,
        )))

    async def finalize(self, contract, bundles, receipts, allowance):
        from agent_memory_postgres import PostgresMemoryRepository

        if contract.query.scope != self.bound_scope or receipts or not 1 <= len(bundles) <= 2:
            raise ValueError("unsupported PostgreSQL test inventory")
        pool = self.kernel._repository.pool
        async with self.kernel.serving_access(self.bound_scope), pool.connection() as exporter:
            async with exporter.transaction():
                await exporter.execute(_REPEATABLE)
                cursor = await exporter.execute("SELECT pg_export_snapshot() AS snapshot")
                snapshot = (await cursor.fetchone())["snapshot"]
                repo = PostgresMemoryRepository(_GuardPool(pool, snapshot))
                checked = []
                for bundle in bundles:
                    checked.append(await repo.guard_retrieval_delivery(contract.query, bundle))
                return FinalizedEvidence(tuple(checked))


class PostgresQwenResearch(probe.GuardedQwenResearch):
    async def run_case(self, case):
        from agent_memory_postgres import build_postgres_kernel
        from psycopg import AsyncConnection, sql

        dsn = os.environ["AGENT_MEMORY_TEST_POSTGRES_DSN"]
        parsed = urlsplit(dsn)
        if (parsed.scheme not in ("postgresql", "postgres")
                or "test" not in unquote(parsed.path.lstrip("/")).casefold()):
            raise ValueError("a disposable PostgreSQL test database is required")
        schema = "v8_bridge_" + uuid4().hex
        params = dict(parse_qsl(parsed.query))
        params["options"] = f"-csearch_path={schema}"
        isolated = parsed._replace(query=urlencode(params)).geturl()
        name = sql.Identifier(schema)
        async with await AsyncConnection.connect(dsn, autocommit=True) as conn:
            await conn.execute(sql.SQL("CREATE SCHEMA {}").format(name))
            try:
                kernel = build_postgres_kernel(isolated, max_pool_size=4, require_delivery_guard=True)
                async with AgentMemory(kernel, MemoryScope(schema, session_id="one")) as memory:
                    await self.check_guarded(memory, _PostgresFixture(memory), case)
            finally:
                await conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(name))
