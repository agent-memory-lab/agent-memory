"""Opt-in, async lexical candidate plugin for an agent's retrieval pipeline.

The plugin owns no memory store or background worker. Hosts can inject any
trusted scoped evidence source, or use the bundled SQLite indexed evidence source.
"""

import asyncio
from typing import TYPE_CHECKING

from ..domain import MemoryScope
from .lexical import LexicalSearchResult
from .scoped_lexical import ScopedEvidenceSource, scoped_lexical_candidates

if TYPE_CHECKING:
    from ..sqlite import SQLiteMemoryRepository


class LexicalCandidatePlugin:
    """An optional candidate source; it does not replace the default recall path."""

    def __init__(
        self,
        source: ScopedEvidenceSource,
        *,
        limit: int = 8,
        max_items: int = 128,
        max_item_chars: int = 2048,
    ) -> None:
        self._source = source
        self._limit = limit
        self._max_items = max_items
        self._max_item_chars = max_item_chars

    @classmethod
    def from_sqlite(
        cls,
        repository: "SQLiteMemoryRepository",
        *,
        limit: int = 8,
        max_items: int = 128,
    ) -> "LexicalCandidatePlugin":
        """Use the incremental SQLite lexical index with evidence-preserving source spans."""
        from .sqlite_source import SQLiteRecentEventEvidenceSource

        return cls(
            SQLiteRecentEventEvidenceSource(repository),
            limit=limit,
            max_items=max_items,
        )

    async def candidates(
        self, query_text: str, scope: MemoryScope, *, limit: int | None = None
    ) -> LexicalSearchResult:
        """Return ranked evidence; a host may tighten the configured result limit."""
        result_limit = self._limit
        if limit is not None:
            if type(limit) is not int or not 1 <= limit <= 128:
                raise ValueError("limit must be between 1 and 128")
            if type(result_limit) is not int or not 1 <= result_limit <= 128:
                raise ValueError("configured limit must be between 1 and 128")
            result_limit = min(result_limit, limit)
        return await asyncio.to_thread(
            scoped_lexical_candidates,
            query_text,
            scope,
            self._source,
            limit=result_limit,
            max_items=self._max_items,
            max_item_chars=self._max_item_chars,
        )
