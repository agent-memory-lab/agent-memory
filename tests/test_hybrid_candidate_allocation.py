"""Synthetic candidate-level ablation; no embedding or model calls."""
import asyncio
from datetime import datetime, timezone

import pytest

from agent_memory.domain import MemoryChannel, MemoryItem, MemoryKind, MemoryScope
from agent_memory.extensions.protocol import RetrievalCandidate
from agent_memory.retrieval.hybrid import HybridCandidatePlugin, ScopedRetrievalCandidate
from agent_memory.retrieval.lexical import EvidenceItem
from agent_memory.retrieval.lexical_plugin import LexicalCandidatePlugin
from agent_memory.retrieval.scoped_lexical import ScopedEvidenceItem, ScopeIsolationError


NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = MemoryScope("synthetic-hybrid", user_id="one")
OTHER = MemoryScope("synthetic-hybrid", user_id="two")


def item(identity, text):
    return MemoryItem(identity, MemoryKind.EVENT, text, 0.1, NOW)


class LexicalSource:
    def __init__(self, size):
        self.rows = [
            ScopedEvidenceItem(SCOPE, EvidenceItem(
                item(f"lex-{i}", "keyword"), MemoryChannel.SEMANTIC, (f"lex-{i}",)
            )) for i in range(size)
        ]

    def load(self, scope, *, limit):
        assert scope == SCOPE
        return self.rows[:limit]


class AdditionalSource:
    def __init__(self, method="semantic", *, size=20, scope=SCOPE, overrun=False):
        self.method = method
        self.size = size
        self.scope = scope
        self.overrun = overrun
        self.limits = []

    async def candidates(self, query_text, scope, *, limit):
        assert scope == SCOPE
        self.limits.append(limit)
        count = limit + 1 if self.overrun else min(self.size, limit)
        return [
            ScopedRetrievalCandidate(self.scope, RetrievalCandidate(
                item=item(f"{self.method}-{i}", "paraphrased evidence"),
                channel=MemoryChannel.SEMANTIC, rank=i+1,
                source_event_ids=(f"{self.method}-{i}",),
                retriever=self.method, retrieval_method=self.method,
            )) for i in range(count)
        ]


def test_fixed_capacity_ablation_exposes_lexical_starvation():
    async def scenario():
        lexical = LexicalCandidatePlugin(LexicalSource(4), limit=4)
        baseline_source, balanced_source = AdditionalSource(), AdditionalSource()
        baseline = await HybridCandidatePlugin(
            lexical, [baseline_source], max_candidates=4, max_results=4,
        ).candidates("keyword", SCOPE)
        balanced = await HybridCandidatePlugin(
            lexical, [balanced_source], max_candidates=4, max_results=4,
            candidate_allocation="balanced",
        ).candidates("keyword", SCOPE)

        assert baseline_source.limits == []
        assert balanced_source.limits == [2]
        assert baseline.fusion.trace.input_count == balanced.fusion.trace.input_count == 4
        assert baseline.lexical_trace.returned_count == 4
        assert balanced.lexical_trace.returned_count == 2
        assert baseline.fusion.trace.method_counts == (("lexical", 4),)
        assert balanced.fusion.trace.method_counts == (("lexical", 2), ("semantic", 2))
        assert "semantic-0" not in {c.item.id for c in baseline.fusion.candidates}
        assert "semantic-0" in {c.item.id for c in balanced.fusion.candidates}

    asyncio.run(scenario())


def test_unused_earlier_slots_flow_forward_within_total_cap():
    async def scenario():
        lexical = LexicalCandidatePlugin(LexicalSource(1), limit=8)
        first = AdditionalSource(size=1)
        second = AdditionalSource("ontology")
        result = await HybridCandidatePlugin(
            lexical, [first, second], max_candidates=8, max_results=8,
            candidate_allocation="balanced",
        ).candidates("keyword", SCOPE)
        assert first.limits == [3]
        assert second.limits == [6]
        assert result.fusion.trace.input_count == 8
        assert result.fusion.trace.method_counts == (
            ("lexical", 1), ("ontology", 6), ("semantic", 1)
        )

    asyncio.run(scenario())


@pytest.mark.parametrize("bad", ["scope", "overrun"])
def test_balanced_preserves_fail_closed_boundaries(bad):
    async def scenario():
        lexical = LexicalCandidatePlugin(LexicalSource(4), limit=4)
        source = AdditionalSource(scope=OTHER if bad == "scope" else SCOPE,
                                  overrun=bad == "overrun")
        with pytest.raises(ScopeIsolationError):
            await HybridCandidatePlugin(
                lexical, [source], max_candidates=4, max_results=4,
                candidate_allocation="balanced",
            ).candidates("keyword", SCOPE)
        assert source.limits == [2]

    asyncio.run(scenario())


def test_lexical_override_cannot_expand_configured_cap():
    async def scenario():
        lexical = LexicalCandidatePlugin(LexicalSource(4), limit=2)
        assert len((await lexical.candidates("keyword", SCOPE, limit=4)).candidates) == 2
        assert len((await lexical.candidates("keyword", SCOPE, limit=1)).candidates) == 1
        with pytest.raises(ValueError):
            await lexical.candidates("keyword", SCOPE, limit=True)
        result = await HybridCandidatePlugin(
            lexical, max_candidates=1, max_results=1, candidate_allocation="balanced",
        ).candidates("keyword", SCOPE)
        assert result.fusion.trace.input_count == 1

    asyncio.run(scenario())


def test_balanced_rejects_insufficient_capacity_and_unknown_policy():
    lexical = LexicalCandidatePlugin(LexicalSource(1))
    with pytest.raises(ValueError, match="one slot per source"):
        HybridCandidatePlugin(lexical, [AdditionalSource()], max_candidates=1,
                              max_results=1, candidate_allocation="balanced")
    with pytest.raises(ValueError, match="candidate_allocation"):
        HybridCandidatePlugin(lexical, candidate_allocation="unknown")
