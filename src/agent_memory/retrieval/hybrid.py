"""Opt-in, bounded fusion of lexical and host-provided retrieval candidates."""

from dataclasses import dataclass
from typing import Protocol, Sequence

from .fusion import CandidateFusionResult, fuse_candidates
from ..domain import MemoryScope
from .lexical_plugin import LexicalCandidatePlugin
from .lexical import LexicalSearchTrace
from ..extensions.protocol import RetrievalCandidate
from .scoped_lexical import ScopeIsolationError


@dataclass(frozen=True, slots=True)
class ScopedRetrievalCandidate:
    """A candidate labelled with the scope of its authoritative source record."""

    scope: MemoryScope
    candidate: RetrievalCandidate


class AdditionalCandidateSource(Protocol):
    """A trusted host adapter; it must never copy a requested scope onto data."""

    async def candidates(
        self, query_text: str, scope: MemoryScope, *, limit: int
    ) -> Sequence[ScopedRetrievalCandidate]: ...


@dataclass(frozen=True, slots=True)
class HybridCandidateResult:
    fusion: CandidateFusionResult
    lexical_trace: LexicalSearchTrace


class HybridCandidatePlugin:
    """A separate candidate pipeline; the default memory recall stays unchanged."""

    def __init__(
        self,
        lexical: LexicalCandidatePlugin,
        additional_sources: Sequence[AdditionalCandidateSource] = (),
        *,
        max_candidates: int = 256,
        max_results: int = 8,
        allocation_policy: str = "lexical-first",
    ) -> None:
        if len(additional_sources) > 4:
            raise ValueError("at most four additional candidate sources are supported")
        if isinstance(max_candidates, bool) or not isinstance(max_candidates, int) or not 1 <= max_candidates <= 256:
            raise ValueError("max_candidates must be between 1 and 256")
        if isinstance(max_results, bool) or not isinstance(max_results, int) or not 1 <= max_results <= max_candidates:
            raise ValueError("max_results must be between 1 and max_candidates")
        if allocation_policy not in ("lexical-first", "balanced"):
            raise ValueError("unknown candidate allocation policy")
        if allocation_policy == "balanced" and max_candidates < 1 + len(additional_sources):
            raise ValueError("balanced allocation needs at least one slot per source")
        self._allocation_policy = allocation_policy
        self._lexical = lexical
        self._sources = tuple(additional_sources)
        self._max_candidates = max_candidates
        self._max_results = max_results

    async def candidates(
        self, query_text: str, scope: MemoryScope
    ) -> HybridCandidateResult:
        # Reserve an opportunity for each independent retrieval route before
        # ranking. Unused capacity flows forward; no route is invoked twice.
        balanced = self._allocation_policy == "balanced"
        lexical_limit = min(128, self._max_candidates // (1 + len(self._sources))) if balanced else self._max_candidates
        if balanced:
            lexical_result = await self._lexical.candidates(query_text, scope, limit=lexical_limit)
        else:
            lexical_result = await self._lexical.candidates(query_text, scope)
        combined = list(lexical_result.candidates)
        if len(combined) > lexical_limit:
            raise ValueError("lexical source exceeded the candidate budget")

        for index, source in enumerate(self._sources):
            remaining = self._max_candidates - len(combined)
            if remaining == 0:
                break
            limit = remaining // (len(self._sources) - index) if balanced else remaining
            batch = await source.candidates(query_text, scope, limit=limit)
            if not isinstance(batch, Sequence) or isinstance(batch, (str, bytes)):
                raise ScopeIsolationError("candidate source must return a bounded sequence")
            if len(batch) > limit:
                raise ScopeIsolationError("candidate source exceeded the candidate budget")
            for record in batch:
                if not isinstance(record, ScopedRetrievalCandidate):
                    raise ScopeIsolationError("candidate source returned an unlabelled item")
                if not isinstance(record.scope, MemoryScope) or record.scope != scope:
                    raise ScopeIsolationError("candidate source returned another scope")
                if not isinstance(record.candidate, RetrievalCandidate):
                    raise ScopeIsolationError("candidate source returned an invalid candidate")
                combined.append(record.candidate)

        return HybridCandidateResult(
            fusion=fuse_candidates(
                combined,
                max_candidates=self._max_candidates,
                max_results=self._max_results,
            ),
            lexical_trace=lexical_result.trace,
        )
