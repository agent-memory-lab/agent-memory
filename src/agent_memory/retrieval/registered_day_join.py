"""Explicit historical research over two host-registered native calendar fields.

No general historical search, model extraction, inferred entity binding, or
cross-request proof reuse. All three pair reads use the same native authority
and fixed valid/known coordinates. The host must separately register canonical
event identities to plain fields in the authoritative kernel configuration.
This path cannot adjudicate disagreements between independent sources.
"""
from dataclasses import asdict, replace

from ..domain import (
    PROTOCOL_VERSION, Citation, MemoryBundle, MemoryChannel, MemoryItem,
    MemoryKind, RetrievalTrace,
)
from ..kernel import MemoryKernel
from .evidence_research import EvidenceResearchLoop
from .evidence_research_contracts import (
    EvidenceUse, FinalizedEvidence, ReaderAssessment, RetrievalBatch, digest,
)
from .fact_delivery import historical_fact_snapshot_bundle
from .fact_lookup import FactAnswer, validate_fact_pair
from .packing import token_estimate
from .requirement_graph import EvidenceRequirementGraph
from .temporal_history import TemporalHistoryUnavailable
from .temporal_join import DateWitness, DayJoinResolver, TemporalJoinPlan, _day


class _RegisteredDayJoinBackend:
    supports_history = True
    guard_reader_input = True
    require_complete_retrieval = True

    def __init__(self, memory, plan):
        memory._require_initialized()
        if type(plan) is not TemporalJoinPlan:
            raise ValueError("host_day_join_plan_required")
        query = plan.contract.query
        if (query.scope != memory.scope or query.valid_at is None or query.known_at is None
                or plan.contract.identity_review_sha256 is not None):
            raise ValueError("explicit_local_historical_day_join_required")
        kernel = memory.provider
        if not isinstance(kernel, MemoryKernel):
            raise ValueError("native_registered_day_join_required")
        self.repository = kernel._repository
        self.capabilities = kernel.manifest().capabilities
        if (not self.capabilities.final_delivery_guard
                or not callable(getattr(self.repository, "read_fact_pair", None))
                or kernel.retrieval_options.lossless_packing_budget is not None):
            raise ValueError("native_registered_day_join_required")
        if (query.limit > memory.limits.max_recall_items
                or query.token_budget > memory.limits.max_context_tokens):
            raise ValueError("registered_day_query_exceeds_memory_limits")
        groups = tuple(kernel._fact_questions.get(o.search_text.strip())
                       for _, o in plan.operands)
        validate_fact_pair(query.scope, groups)
        if any(
            kernel._fact_event_fields.get((operand.entity_id, operand.event_id)) != group.claim_key
            for (_, operand), group in zip(plan.operands, groups, strict=True)
        ):
            raise ValueError("operand_field_mismatch")
        self.kernel, self.plan, self.groups = kernel, plan, groups
        self.bound_scope = query.scope

    def _empty(self, request_id):
        return MemoryBundle(
            (), (), (), (), (), 0, {"protocol_version": PROTOCOL_VERSION},
            self.capabilities, request_id=request_id,
        )

    async def _read(self, contract, request_id):
        query = contract.query
        if contract.fingerprint != self.plan.contract.fingerprint:
            return self._empty(request_id), "registered_day_contract_mismatch"
        if (query.limit < 2 or contract.limits.max_evidence_items < 2
                or MemoryChannel.SEMANTIC not in query.channels):
            return self._empty(request_id), "registered_day_budget_insufficient"
        try:
            pair = await self.repository.read_fact_pair(
                query.scope, self.groups, valid_at=query.valid_at, known_at=query.known_at,
            )
        except TemporalHistoryUnavailable:
            return self._empty(request_id), "historical_coverage_gap"
        if type(pair) is not tuple or len(pair) != 2:
            return self._empty(request_id), "registered_day_pair_unavailable"

        items = []
        for (_, operand), group, snapshot in zip(self.plan.operands, self.groups, pair):
            point = replace(query, text=operand.search_text, limit=1,
                            include_current_state=True, trace_enabled=False,
                            request_id=request_id)
            checked = historical_fact_snapshot_bundle(point, group, snapshot, self.capabilities)
            fact = FactAnswer.from_bundle(checked)
            if fact.status != "supported":
                return self._empty(request_id), fact.reason
            if not snapshot.registered_source:
                return self._empty(request_id), "registered_day_source_unverified"
            try:
                _day(fact.value)
            except (TypeError, ValueError):
                return self._empty(request_id), "registered_day_value_invalid"
            claim = checked.current_state[0]
            quote = checked.retrieval_metadata["fact_lookup"]["source_quote"]
            source_id = quote["source_event_id"]
            # The original event ID is the public evidence locator. The revision
            # binds the projected historical claim AND its verified source quote.
            items.append(MemoryItem(
                source_id, MemoryKind.EVENT, quote["text"], 1.0, claim.created_at,
                {"key": group.claim_key, "source_event_ids": (source_id,),
                 "version": claim.version,
                 "source_revision": digest(("native-registered-day/1", asdict(claim), quote))},
            ))
        if len({i.id for i in items}) != 2:
            return self._empty(request_id), "registered_day_duplicate_source"
        used = sum(token_estimate(i.text) for i in items)
        if used > query.token_budget:
            return self._empty(request_id), "registered_day_budget_insufficient"
        return MemoryBundle(
            (), tuple(items), (), (), tuple(Citation(i.id, (i.id,)) for i in items),
            used, {"protocol_version": PROTOCOL_VERSION}, self.capabilities,
            request_id=request_id,
        ), None

    async def search(self, contract, requirement, route, allowance):
        if requirement is not None or route != "native":
            return RetrievalBatch(self._empty(allowance.call_id),
                                  partial_reason="registered_day_route_unsupported")
        async with self.kernel.serving_access(self.bound_scope):
            bundle, reason = await self._read(contract, allowance.call_id)
            if reason is None and contract.query.trace_enabled:
                # Trace the two immutable source events, not unprojected claim
                # history or any discarded partial operand.
                trace = RetrievalTrace(
                    scope=self.bound_scope, request_id=allowance.call_id,
                    bundle_id=bundle.bundle_id,
                    returned_memory_ids=tuple(i.id for i in bundle.relevant_memories),
                    returned_versions={i.id: 1 for i in bundle.relevant_memories},
                    policy_version=contract.query.policy_version,
                    token_budget=contract.query.token_budget, token_estimate=bundle.token_estimate,
                    candidate_count=2, selected_count=2, truncated=False,
                    run_id=contract.query.run_id, idempotency_key=allowance.call_id,
                    delivery_stage="pre_delivery",
                )
                recorded = await self.repository.save_fact_lookup_trace(trace)
                if recorded is not None:
                    bundle = replace(bundle, bundle_id=recorded)
        return RetrievalBatch(bundle, partial_reason=reason)

    async def finalize(self, contract, bundles, receipts, allowance):
        if len(bundles) != 1 or receipts:
            return FinalizedEvidence(())
        async with self.kernel.serving_access(self.bound_scope):
            fresh, reason = await self._read(contract, allowance.call_id)
            if (reason is not None
                    or fresh.relevant_memories != bundles[0].relevant_memories
                    or fresh.citations != bundles[0].citations):
                return FinalizedEvidence(())
        return FinalizedEvidence(bundles)

    def witnesses(self, plan, records):
        # Only the backend's ordered, complete pair reaches the reader after
        # its input guard. No free-text identity inference or reader-supplied dates.
        if plan.contract.fingerprint != self.plan.contract.fingerprint or len(records) != 2:
            return ()
        return tuple(DateWitness.bind(plan, rid, record, offset=0, day=record.text)
                     for (rid, _), record in zip(plan.operands, records))

    async def reader(self, contract, records, allowance):
        if contract.fingerprint != self.plan.contract.fingerprint or len(records) != 2:
            return ReaderAssessment()
        supports = tuple(EvidenceUse(rid, (record.key,))
                         for (rid, _), record in zip(self.plan.operands, records))
        return ReaderAssessment(supports=(
            *supports, EvidenceUse(self.plan.relation_id, tuple(r.key for r in records)),
        ))


async def research_registered_days(memory, plan, *, decision_sink=None):
    """Run the existing proof-producing research loop on a closed native pair.

    Host-only opt-in. The result's original event IDs and revision digests are
    request-local evidence, never a reusable authorization or proof of all
    possible free-text contradictions. The default research route is unchanged.
    """
    backend = _RegisteredDayJoinBackend(memory, plan)
    contract = plan.contract
    graph = EvidenceRequirementGraph.for_contract(
        contract, ((plan.relation_id, tuple(rid for rid, _ in plan.operands)),),
    )
    resolver = DayJoinResolver(plan, backend.witnesses)
    return await EvidenceResearchLoop(
        backend, backend.reader, temporal_resolver=resolver, day_join_verifier=resolver,
        reader_model_calls=0, requirement_graph=graph, decision_sink=decision_sink,
        proof_context_sha256=digest(("native-registered-day-research/2",
                                    tuple(asdict(g) for g in backend.groups))),
    ).answer(contract)
