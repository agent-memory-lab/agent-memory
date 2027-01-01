"""Host-driven, single-event-loop refresh for one open research question.

The host must notify this instance of source, range (including insertions into
empty ranges), policy and permission changes. This is not a durable changefeed,
an authorization check, or a cache. Never publish a result across another
await without a new delivery guard. Registered questions stay on their own path.
"""
import asyncio

from .evidence_proof import ProvenResearchResult, validate_proven_result
from .evidence_research import EvidenceResearchLoop
from .evidence_research_contracts import QueryContract, ResearchResult


class OpenProofRefresh:
    """Re-execute once per request. Retain no answer, evidence or reusable proof.

    Revisions are local success counters. The only comparison state is a
    governed digest of the last answer, discarded on invalidation or failure.
    A host invalidation resets the comparison baseline even for equal text.
    """

    def __init__(self, contract: QueryContract):
        if type(contract) is not QueryContract or contract.registered_question is not None:
            raise ValueError("open_question_required")
        self._contract = contract.fingerprint
        self._pending = None
        self._answer_digest = None
        self._content_revision = self._proof_revision = 0

    @property
    def revisions(self):
        """(content, proof) at last success, never a freshness guarantee."""
        return self._content_revision, self._proof_revision

    def invalidate(self):
        """Fence even a running refresh whose original sources still exist."""
        if self._pending is not None:
            self._pending.set()
        self._answer_digest = None

    async def refresh(
        self, loop: EvidenceResearchLoop, contract: QueryContract, *, _fence=None,
        _temporal_support=None,
    ) -> ResearchResult:
        if self._pending is not None:
            raise RuntimeError("proof_refresh_in_progress")
        if (type(contract) is not QueryContract or contract.fingerprint != self._contract
                or type(loop) is not EvidenceResearchLoop or loop.proof_context_sha256 is None
                or loop.requirement_graph is None):
            raise ValueError("bound_proof_refresh_required")
        self._pending = asyncio.Event() if _fence is None else _fence
        last = self._answer_digest
        self._answer_digest = None
        try:
            # No automatic retry, even on invalidation. One contract budget also
            # covers an empty result, every follow-up and all guard operations.
            result = await loop.answer(
                contract, _invalidated=self._pending, _temporal_support=_temporal_support,
            )
            if self._pending.is_set():
                # Discard even diagnostic evidence keys, preserving actual costs.
                return ResearchResult(
                    status="partial", answer=None, reason="refresh_invalidated",
                    calls=result.calls, reserved_tokens=result.reserved_tokens,
                    model_calls=result.model_calls,
                    model_call_reservations=result.model_call_reservations,
                    unknown_model_usage_calls=result.unknown_model_usage_calls,
                    known_input_tokens=result.known_input_tokens,
                    known_output_tokens=result.known_output_tokens,
                )
            if type(result) is not ProvenResearchResult:
                if result.status != "partial":
                    raise ValueError("refresh_proof_required")
                return result
            validate_proven_result(result)
            content = result.proof.content
            if (content.contract_fingerprint != self._contract
                    or content.graph_fingerprint != loop.requirement_graph.fingerprint
                    or content.host_context_sha256 != loop.proof_context_sha256):
                raise ValueError("refresh_binding_changed")
            self._answer_digest = content.answer_sha256
            self._content_revision += int(last != self._answer_digest)
            self._proof_revision += 1
            return result
        finally:
            self._pending = None
