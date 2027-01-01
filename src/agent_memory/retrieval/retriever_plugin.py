"""Plugin Protocol v1 adapter for scope-checked lexical retrieval."""

import asyncio
from typing import TYPE_CHECKING

from ..domain import MemoryQuery
from ..extensions.protocol import (
    PluginContext,
    PluginHealth,
    PluginHealthStatus,
    RetrievalCandidate,
)
from ..extensions.registry import (
    PluginError,
    PluginErrorCode,
    PluginFailureMode,
    PluginKind,
    PluginManifest,
    PluginResourceLimits,
)
from .scoped_lexical import ScopedEvidenceSource, scoped_lexical_candidates

if TYPE_CHECKING:
    from ..extensions.loader import PluginLoader
    from ..sqlite import SQLiteMemoryRepository


class ScopedLexicalRetrieverPlugin:
    """Optional retriever that consumes authoritative, scope-labelled evidence."""

    def __init__(self, source: ScopedEvidenceSource, *, max_candidates: int = 8) -> None:
        if type(max_candidates) is not int or not 1 <= max_candidates <= 100:
            raise ValueError("max_candidates must be an integer in 1..100")
        self._source = source
        self._whole_repository = None
        self._context: PluginContext | None = None
        self._manifest = PluginManifest(
            name="scoped-lexical",
            version="0.1.0",
            kind=PluginKind.RETRIEVER,
            capabilities=("lexical.search",),
            requires={"core": ">=0.1,<1.0"},
            config_schema={"type": "object", "additionalProperties": False},
            resource_limits=PluginResourceLimits(
                timeout_ms=1_000,
                max_candidates=max_candidates,
                max_batch_size=128,
                max_concurrency=4,
            ),
            failure_mode=PluginFailureMode.FAIL_CLOSED,
        )

    @classmethod
    def from_sqlite(
        cls, repository: "SQLiteMemoryRepository", *, whole_events: bool = False,
        max_candidates: int = 8,
    ) -> "ScopedLexicalRetrieverPlugin":
        from .sqlite_source import SQLiteRecentEventEvidenceSource

        if type(whole_events) is not bool:
            raise TypeError("whole_events must be a boolean")
        plugin = cls(SQLiteRecentEventEvidenceSource(repository), max_candidates=max_candidates)
        if whole_events:
            plugin._whole_repository = repository
        return plugin

    def plugin_manifest(self) -> PluginManifest:
        return self._manifest

    async def initialize(self, context: PluginContext) -> None:
        if self._context is not None:
            raise PluginError(
                "retriever is already initialized",
                code=PluginErrorCode.INVALID_IMPLEMENTATION,
            )
        self._context = context

    async def health(self) -> PluginHealth:
        if self._context is None:
            return PluginHealth(PluginHealthStatus.UNAVAILABLE, "retriever is not active")
        return PluginHealth(PluginHealthStatus.READY)

    async def close(self) -> None:
        self._context = None

    async def retrieve(
        self, query: MemoryQuery, context: PluginContext
    ) -> tuple[RetrievalCandidate, ...]:
        if context is not self._context or context.cancelled or context.expired:
            raise PluginError(
                "retriever context is not active",
                code=PluginErrorCode.PLUGIN_LOAD_FAILED,
            )
        if query.scope != context.scope:
            raise PluginError(
                "retrieval query is outside the trusted plugin scope",
                code=PluginErrorCode.INVALID_IMPLEMENTATION,
                field="scope",
            )
        if query.valid_at is not None or query.known_at is not None:
            # This index contract exposes current evidence only; neither axis
            # can be reconstructed safely from an item's occurrence time.
            raise PluginError(
                "scoped lexical retriever does not support historical query constraints",
                code=PluginErrorCode.INVALID_IMPLEMENTATION,
                field="valid_at" if query.valid_at is not None else "known_at",
            )
        limits = context.resource_limits
        result = await asyncio.to_thread(
            scoped_lexical_candidates,
            query.text,
            query.scope,
            self._source,
            limit=min(query.limit, limits.max_candidates, 128),
            max_items=min(limits.max_batch_size, 512),
            channels=query.channels,
        )
        candidates = tuple(result.candidates)
        if self._whole_repository is not None and candidates:
            from .sqlite_event_windows import complete_lexical

            candidates = await asyncio.to_thread(
                complete_lexical, self._whole_repository, query.scope, candidates
            )
        if context is not self._context or context.cancelled or context.expired:
            raise PluginError(
                "retriever context expired before returning candidates",
                code=PluginErrorCode.PLUGIN_LOAD_FAILED,
            )
        return candidates


def register_sqlite_lexical_retriever(
    loader: "PluginLoader", repository: "SQLiteMemoryRepository", *, whole_events: bool = False,
    max_candidates: int = 8,
) -> None:
    """Register an opt-in local retriever without changing the default recall path."""
    loader.register(
        name="scoped-lexical",
        kind=PluginKind.RETRIEVER,
        factory=lambda: ScopedLexicalRetrieverPlugin.from_sqlite(
            repository, whole_events=whole_events, max_candidates=max_candidates,
        ),
    )
