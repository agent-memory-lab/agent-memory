from __future__ import annotations

from collections.abc import Collection, Mapping
from pathlib import Path

from .domain import MemoryCapabilities
from .kernel import MemoryKernel
from .operations.restore_readiness import RestoreReadiness
from .ports import (
    ClaimExtractor,
    ConsolidationScheduler,
    EmbeddingProvider,
    MemoryPolicy,
    Reranker,
)
from .providers import (
    EmbeddingReranker,
    MetadataClaimExtractor,
    ReciprocalRankFusionReranker,
    TrustedMemoryPolicy,
)
from .retrieval.fact_lookup import FactGroup
from .retrieval.lossless_packing import LosslessBudget
from .sqlite import SQLiteMemoryRepository


def build_local_kernel(
    database_path: str | Path,
    *,
    extractor: ClaimExtractor | None = None,
    policy: MemoryPolicy | None = None,
    reranker: Reranker | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    consolidation_scheduler: ConsolidationScheduler | None = None,
    trusted_evaluator_ids: Collection[str] | None = None,
    enable_query_facets: bool = False,
    packing_version: str = "v2",
    passage_reranker: Reranker | None = None,
    enable_source_context: bool = True,
    lossless_packing_budget: LosslessBudget | None = None,
    fact_questions: Mapping[str, FactGroup] | None = None,
    restore_readiness: RestoreReadiness | None = None,
    require_delivery_guard: bool = False,
) -> MemoryKernel:
    """Build the native kernel; source-context expansion is independently switchable."""
    base_reranker = reranker or ReciprocalRankFusionReranker()
    return MemoryKernel(
        repository=SQLiteMemoryRepository(database_path, enable_query_facets=enable_query_facets),
        extractor=extractor or MetadataClaimExtractor(),
        policy=policy or TrustedMemoryPolicy(),
        reranker=(
            EmbeddingReranker(embedding_provider, fallback=base_reranker)
            if embedding_provider
            else base_reranker
        ),
        provider_name="sqlite-local",
        consolidation_scheduler=consolidation_scheduler,
        trusted_evaluator_ids=trusted_evaluator_ids,
        packing_version=packing_version,
        passage_reranker=passage_reranker,
        enable_source_context=enable_source_context,
        lossless_packing_budget=lossless_packing_budget,
        fact_questions=fact_questions,
        restore_readiness=restore_readiness,
        require_delivery_guard=require_delivery_guard,
        capabilities=MemoryCapabilities(
            automatic_extraction=extractor is not None,
            memory_blocks=True,
            semantic_reranking=embedding_provider is not None,
        ),
    )
