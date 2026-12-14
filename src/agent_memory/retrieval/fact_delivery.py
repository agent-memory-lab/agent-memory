"""Point retrieval uses complete assertions and the normal pre-delivery trace."""

from dataclasses import replace
from time import perf_counter

from ..domain import (
    PROTOCOL_VERSION,
    Citation,
    MemoryBundle,
    MemoryChannel,
    RetrievalTrace,
)
from .delivery_guard import filter_delivery, require_validated_delivery
from .fact_lookup import FactGroupReader, FactSnapshot
from .packing import token_estimate
from .temporal_history import TemporalHistoryUnavailable, claim_as_known, temporal_candidates


def _pack(query, claims, capabilities, budget, bundle_id):
    state = claims if query.include_current_state else ()
    items = (
        ()
        if state or MemoryChannel.SEMANTIC not in query.channels
        else temporal_candidates(
            claims,
            query.text,
            query.limit,
        )
    )

    def count(state, items):
        if budget:
            return budget.measure(state, items)
        return sum(token_estimate(c.text) for c in (*state, *items))

    used = count(state, items)
    if used > query.token_budget:
        state, items = (), ()
        used = count(state, items)
        if used > query.token_budget:
            raise ValueError("reader overhead exceeds token budget")
    ids = {v.id for v in (*state, *items)}
    return MemoryBundle(
        state,
        items,
        (),
        (),
        tuple(Citation(c.id, c.provenance.source_event_ids) for c in claims if c.id in ids),
        used,
        {"protocol_version": PROTOCOL_VERSION, "candidate_count": len(claims)},
        capabilities,
        bundle_id=bundle_id,
        request_id=query.request_id,
    )


async def retrieve_fact(
    repository: FactGroupReader, query, group, capabilities, budget, clock, bundle_id
):
    historical = query.valid_at is not None or query.known_at is not None
    started = perf_counter()
    now = clock()
    valid_at, known_at = query.valid_at or now, query.known_at or now

    async def read(at, known):
        try:
            return await repository.read_fact_group(query.scope, group, valid_at=at, known_at=known)
        except TemporalHistoryUnavailable:
            return FactSnapshot((), partial_reason="historical_coverage_gap")

    snapshot = await read(valid_at, known_at)
    read_ms = (perf_counter() - started) * 1000
    before = snapshot
    claims = before.claims
    if historical:
        claims = tuple(claim_as_known(c, known_at) for c in claims)
    bundle = _pack(query, claims, capabilities, budget, bundle_id)
    if query.trace_enabled:
        selected = (*bundle.current_state, *bundle.relevant_memories)
        versions = {c.id: c.version for c in before.claims if any(v.id == c.id for v in selected)}
        trace = RetrievalTrace(
            scope=query.scope,
            request_id=query.request_id,
            bundle_id=bundle.bundle_id,
            returned_memory_ids=tuple(v.id for v in selected),
            returned_versions=versions,
            policy_version=query.policy_version,
            token_budget=query.token_budget,
            token_estimate=bundle.token_estimate,
            candidate_count=len(before.claims),
            selected_count=len(selected),
            truncated=len(selected) < len(before.claims),
            run_id=query.run_id,
            idempotency_key=query.request_id,
            delivery_stage="pre_delivery",
        )
        recorded = await repository.save_fact_lookup_trace(trace)
        if recorded is not None:
            bundle = replace(bundle, bundle_id=recorded)
    validation_ms = 0.0
    recheck = query.trace_enabled or budget is not None
    if recheck:
        start = perf_counter()
        if not historical:
            valid_at = known_at = clock()
        snapshot = await read(valid_at, known_at)
        validation_ms = (perf_counter() - start) * 1000
    bundle = validate_fact_snapshot(query, group, snapshot, bundle,
                                    valid_at=valid_at, known_at=known_at)
    metadata = dict(bundle.retrieval_metadata)
    metadata["fact_lookup"] = {
        **metadata["fact_lookup"],
        "initial_records": before.records_read,
        "initial_versions": before.history_rows_read,
        "final_records": snapshot.records_read,
        "final_versions": snapshot.history_rows_read,
        "read_snapshots": 1 + int(recheck),
        "initial_read_ms": read_ms,
        "final_read_ms": validation_ms,
    }
    bundle = replace(bundle, retrieval_metadata=metadata)
    if budget is not None:
        return budget.finalize_bundle(bundle, query.token_budget)
    return bundle


def validate_fact_snapshot(query, group, snapshot, bundle, *, valid_at, known_at):
    """Reuse the native delivery checks for a captured authorized fact snapshot."""
    # Only the adapter can construct this snapshot. It already checked source
    # liveness, exact visible partition and (for legacy claims) protected lineage.
    sources = {s for c in snapshot.claims for s in c.provenance.source_event_ids}
    bundle = filter_delivery(
        bundle,
        query=query,
        valid_at=valid_at,
        known_at=known_at,
        claims=snapshot.claims if group.claim_key else (),
        atoms=() if group.claim_key else snapshot.claims,
        atom_info=snapshot.info,
        protected_sources=(),
        events={},
        artifacts={},
        claim_source_ids_live=sources,
    )
    require_validated_delivery(bundle)
    support = bundle.retrieval_metadata["atom_support"]
    if snapshot.partial_reason:
        status, reason = "partial", snapshot.partial_reason
    elif snapshot.info["conflicts"]:
        status, reason = "conflict", "unresolved_assertions"
    elif snapshot.info.get("context_required"):
        status, reason = "context_required", "qualified_assertion"
    elif not snapshot.claims:
        status, reason = "unknown", "no_authorized_assertion"
    elif not bundle.citations:
        status, reason = "partial", "assertion_not_delivered"
    elif group.claim_key and snapshot.source_quote is None:
        status, reason = "partial", "source_quote_unavailable"
    elif group.claim_key and not snapshot.source_quote.get("value_binding"):
        status, reason = "partial", "source_value_unverified"
    elif any(s["basis"] == "assumed_continuity" for s in support.values()):
        status, reason = "partial", "assumed_continuity"
    else:
        status = "supported"
        reason = "verbatim_observation" if group.claim_key else "source_assertion"
    metadata = dict(bundle.retrieval_metadata)
    if query.valid_at is not None or query.known_at is not None:
        metadata.update(
            valid_at=valid_at.isoformat(), known_at=known_at.isoformat(), temporal_kind="claim"
        )
    metadata["fact_lookup"] = {
        "status": status,
        "reason": reason,
        "representation": "claim" if group.claim_key else "atom",
        **(
            {"source_quote": snapshot.source_quote}
            if snapshot.source_quote and bundle.citations
            else {}
        ),
    }
    return replace(bundle, retrieval_metadata=metadata)


def historical_fact_snapshot_bundle(query, group, snapshot, capabilities):
    """Pack one already-authorized native snapshot without another I/O boundary.

    Only the caller's native snapshot is authoritative; never pass a model or
    a cached assertion here. This internal helper does not persist a trace.
    """
    if query.valid_at is None or query.known_at is None:
        raise ValueError("explicit_historical_coordinates_required")
    claims = tuple(claim_as_known(c, query.known_at) for c in snapshot.claims)
    bundle = _pack(query, claims, capabilities, None, query.request_id)
    return validate_fact_snapshot(
        query, group, snapshot, bundle, valid_at=query.valid_at, known_at=query.known_at,
    )
