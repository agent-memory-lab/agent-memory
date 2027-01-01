from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from re import fullmatch
from typing import Any

from agent_memory import MemoryScope


@dataclass(frozen=True, slots=True)
class VectorHit:
    memory_id: str
    distance: float
    block_version: int | None = None
    block_sha256: str | None = None


class PgVectorIndex:
    """Optional semantic index; the relational store remains authoritative."""

    def __init__(self, pool: Any, dimensions: int) -> None:
        if not 8 <= dimensions <= 65535:
            raise ValueError("dimensions must be between 8 and 65535")
        self._pool = pool
        self._dimensions = dimensions

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def initialize(self, *, install_extension: bool = False) -> None:
        async with self._pool.connection() as connection:
            async with connection.transaction():
                from .migration import SCHEMA_LOCK_PARAMS, SCHEMA_LOCK_SQL

                await connection.execute(SCHEMA_LOCK_SQL, SCHEMA_LOCK_PARAMS)
                if install_extension:
                    await connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
                await connection.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS agent_memory_vectors (
                        memory_id text PRIMARY KEY,
                        partition_key text NOT NULL,
                        tenant_id text NOT NULL,
                        namespace text NOT NULL,
                        user_id text,
                        agent_id text,
                        workspace_id text,
                        session_id text,
                        embedding vector({self._dimensions}) NOT NULL,
                        model text NOT NULL,
                        created_at timestamptz NOT NULL DEFAULT now()
                    )
                    """
                )
                # Existing vectors have no trustworthy primary revision. Only an
                # explicit reindex can bind them to a current block.
                await connection.execute(
                    """
                    ALTER TABLE agent_memory_vectors
                        ADD COLUMN IF NOT EXISTS block_version bigint,
                        ADD COLUMN IF NOT EXISTS block_sha256 text
                    """
                )
                await connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS agent_memory_vectors_scope_idx
                    ON agent_memory_vectors(
                        tenant_id, namespace, user_id, agent_id, workspace_id, session_id
                    )
                    """
                )
                await connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS agent_memory_vectors_hnsw_idx
                    ON agent_memory_vectors USING hnsw (embedding vector_cosine_ops)
                    """
                )

    async def upsert(
        self,
        memory_id: str,
        scope: MemoryScope,
        embedding: Sequence[float],
        *,
        model: str,
        block_version: int | None = None,
        block_sha256: str | None = None,
    ) -> None:
        """An unbound write may update only an unbound row in the exact scope."""
        if not model.strip():
            raise ValueError("model is required")
        if block_version is not None or block_sha256 is not None:
            if (
                type(block_version) is not int
                or not 1 <= block_version < 2**63
                or not isinstance(block_sha256, str)
                or not fullmatch("[0-9a-f]{64}", block_sha256)
            ):
                raise ValueError("a positive block version and SHA-256 digest are required")
        vector = self._validated_vector(embedding)
        async with self._pool.connection() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO agent_memory_vectors (
                    memory_id, partition_key, tenant_id, namespace, user_id, agent_id,
                    workspace_id, session_id, embedding, model, block_version, block_sha256
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::vector, %s, %s, %s)
                ON CONFLICT (memory_id) DO UPDATE SET
                    embedding = excluded.embedding,
                    model = excluded.model,
                    block_version = excluded.block_version,
                    block_sha256 = excluded.block_sha256,
                    created_at = now()
                WHERE agent_memory_vectors.partition_key = excluded.partition_key
                  AND (
                    (agent_memory_vectors.block_version IS NULL
                     AND agent_memory_vectors.block_sha256 IS NULL)
                    OR agent_memory_vectors.block_version < excluded.block_version
                    OR (agent_memory_vectors.block_version = excluded.block_version
                        AND agent_memory_vectors.block_sha256 = excluded.block_sha256)
                  )
                """,
                (
                    memory_id,
                    scope.partition_key(),
                    scope.tenant_id,
                    scope.namespace,
                    scope.user_id,
                    scope.agent_id,
                    scope.workspace_id,
                    scope.session_id,
                    self._literal(vector),
                    model,
                    block_version,
                    block_sha256,
                ),
            )
            if cursor.rowcount == 0:
                raise ValueError(
                    "memory id is indexed outside the authorized scope or conflicts "
                    "with the indexed block revision"
                )

    async def search(
        self,
        scope: MemoryScope,
        embedding: Sequence[float],
        *,
        limit: int,
        model: str | None = None,
        require_binding: bool = False,
    ) -> tuple[VectorHit, ...]:
        """Rank visible rows for an exact model. Omitting it searches all models."""
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        vector = self._literal(self._validated_vector(embedding))
        clauses = ["tenant_id = %s", "namespace = %s"]
        params: list[Any] = [scope.tenant_id, scope.namespace]
        for column, value in (
            ("user_id", scope.user_id),
            ("agent_id", scope.agent_id),
            ("workspace_id", scope.workspace_id),
            ("session_id", scope.session_id),
        ):
            clauses.append(f"({column} IS NULL OR {column} = %s)")
            params.append(value)
        if model is not None:
            if not model.strip():
                raise ValueError("model is required")
            clauses.append("model = %s")
            params.append(model)
        if require_binding:
            clauses.append("block_version IS NOT NULL AND block_sha256 IS NOT NULL")
        async with self._pool.connection() as connection:
            cursor = await connection.execute(
                f"""
                SELECT memory_id, block_version, block_sha256, embedding <=> %s::vector AS distance
                FROM agent_memory_vectors
                WHERE {" AND ".join(clauses)}
                ORDER BY embedding <=> %s::vector
                LIMIT %s
                """,
                (vector, *params, vector, limit),
            )
            return tuple(
                VectorHit(
                    memory_id=row["memory_id"],
                    distance=float(row["distance"]),
                    block_version=row["block_version"],
                    block_sha256=row["block_sha256"],
                )
                for row in await cursor.fetchall()
            )

    async def delete(self, memory_id: str, *, scope: MemoryScope) -> None:
        """Remove a vector in the exact scope, without touching primary storage.

        Unlike search visibility, index mutations never include ancestor scopes.
        The scope is required even when the caller has already authorized deletion.
        """
        async with self._pool.connection() as connection:
            await connection.execute(
                "DELETE FROM agent_memory_vectors WHERE memory_id = %s AND partition_key = %s",
                (memory_id, scope.partition_key()),
            )

    def _validated_vector(self, embedding: Sequence[float]) -> tuple[float, ...]:
        if len(embedding) != self._dimensions:
            raise ValueError(
                f"embedding has {len(embedding)} dimensions; expected {self._dimensions}"
            )
        vector = tuple(float(value) for value in embedding)
        if any(value != value or value in (float("inf"), float("-inf")) for value in vector):
            raise ValueError("embedding contains a non-finite value")
        return vector

    @staticmethod
    def _literal(vector: Sequence[float]) -> str:
        return "[" + ",".join(format(value, ".17g") for value in vector) + "]"
