"""Request-local, reviewed ontology identity binding for typed day joins.

Candidate intersection is a search hint, never an identity or authorization
proof. The host must independently review co-reference and event semantics.
No graph writes, automatic merges, persisted identity cache, or model calls.
"""
import asyncio
from dataclasses import asdict, dataclass, replace

from ..domain import MemoryQuery, MemoryScope
from ..ontology.model import OntologyEntityCandidates
from ..ontology.registry import OntologyActivation
from ..ontology.store import SQLiteOntologyStore
from .evidence_research_contracts import (
    CallAllowance, EvidenceGap, EvidenceRecord, EvidenceUse, QueryContract,
    ReaderAssessment, bounded_text, digest,
)
from .temporal_join import (
    EventDateOperand, TemporalJoinPlan, assess_day_join, compile_day_join,
)

POLICY = "reviewed-ontology-day-join/1"
MAX_REFERENCES = 4  # Across each endpoint; at most eight exact lookups.


def _hash(value, name):
    if (type(value) is not str or len(value) != 64
            or any(c not in '0123456789abcdef' for c in value)):
        raise ValueError('invalid_' + name)


def _validate_query(query):
    if type(query) is not MemoryQuery or type(query.scope) is not MemoryScope:
        raise ValueError('typed_memory_query_and_scope_required')
    bounded_text(query.text, 'query_text', 4096)
    bounded_text(query.request_id, 'request_id', 128)
    if query.valid_at is not None or query.known_at is not None:
        raise ValueError('historical_identity_lookup_unsupported')


def _validate_activation(activation, ontology_id):
    if (type(activation) is not OntologyActivation
            or activation.ontology_id != ontology_id
            or type(activation.generation) is not int
            or activation.generation < 0):
        raise ValueError('invalid_ontology_activation')
    bounded_text(activation.version, 'ontology_version', 256)
    _hash(activation.digest, 'ontology_schema_digest')


@dataclass(frozen=True, slots=True)
class EntityEventRequest:
    """All spellings must be host-asserted co-references, not model guesses."""
    references: tuple[str, ...]
    event_id: str
    search_text: str

    def __post_init__(self):
        if (type(self.references) is not tuple or not 1 <= len(self.references) <= MAX_REFERENCES
                or any(type(r) is not str for r in self.references)
                or len(set(self.references)) != len(self.references)):
            raise ValueError('invalid_entity_references')
        for ref in self.references:
            bounded_text(ref, 'entity_reference', 256)
        bounded_text(self.event_id, 'event_id', 128)
        bounded_text(self.search_text, 'event_search', 2048)


@dataclass(frozen=True, slots=True)
class IdentitySnapshot:
    query: MemoryQuery
    actor: str
    ontology_id: str
    activation: OntologyActivation
    index_id: str
    requests: tuple[EntityEventRequest, EntityEventRequest]
    # One result per unique spelling; result ordering is canonical.
    candidates: tuple[tuple[str, OntologyEntityCandidates], ...]
    max_scan: int = 512
    candidate_sources_sha256: str | None = None

    def __post_init__(self):
        _validate_query(self.query)
        if self.candidate_sources_sha256 is not None:
            _hash(self.candidate_sources_sha256, "candidate_sources")
        bounded_text(self.actor, 'identity_actor', 128)
        bounded_text(self.ontology_id, 'ontology_id', 256)
        bounded_text(self.index_id, 'ontology_index_id', 256)
        _validate_activation(self.activation, self.ontology_id)
        if type(self.max_scan) is not int or not 1 <= self.max_scan <= 4096:
            raise ValueError('invalid_entity_scan_limit')
        if (type(self.requests) is not tuple or len(self.requests) != 2
                or any(type(r) is not EntityEventRequest for r in self.requests)):
            raise ValueError('two_entity_event_requests_required')
        refs = tuple(sorted({ref for req in self.requests for ref in req.references}))
        if (type(self.candidates) is not tuple or len(self.candidates) != len(refs)
                or any(type(pair) is not tuple or len(pair) != 2 for pair in self.candidates)
                or tuple(pair[0] for pair in self.candidates) != refs):
            raise ValueError('invalid_candidate_snapshot_shape')
        for _, c in self.candidates:
            if (type(c) is not OntologyEntityCandidates or c.scope != self.query.scope
                    or c.ontology_id != self.ontology_id
                    or c.ontology_version != self.activation.version
                    or type(c.complete) is not bool
                    or type(c.entity_ids) is not tuple
                    or len(c.entity_ids) > self.max_scan
                    or any(type(e) is not str for e in c.entity_ids)
                    or tuple(sorted(set(c.entity_ids))) != c.entity_ids
                    or not c.complete and c.entity_ids):
                raise ValueError('invalid_scoped_entity_candidates')
            for entity_id in c.entity_ids:
                bounded_text(entity_id, 'candidate_entity_id', 128)

    @property
    def fingerprint(self):
        return digest((POLICY, asdict(self)))

    def endpoint(self, ordinal):
        if type(ordinal) is not int or not 0 <= ordinal < 2:
            raise ValueError('invalid_endpoint_ordinal')
        values = dict(self.candidates)
        groups = tuple(values[ref] for ref in self.requests[ordinal].references)
        if not all(c.complete for c in groups):
            return 'incomplete', ()
        if any(not c.entity_ids for c in groups):
            return 'unknown', ()
        common = set(groups[0].entity_ids)
        for c in groups[1:]:
            common.intersection_update(c.entity_ids)
        ids = tuple(sorted(common))
        return ('conflict' if not ids else 'candidate' if len(ids) == 1 else 'ambiguous'), ids


async def read_identity_snapshot(
    query, requests, *, actor, ontology_id, catalog, store, max_scan=512, backend=None,
):
    """Use the existing exact-partition lookup. No historical interpretation.

    Activation and index ID are checked before and after the bounded reads.
    This is NOT a common multi-store transaction or an authorization snapshot.
    Supply the same native SQLiteResearchBackend here and to the reader
    to bind visible source revisions before review. Without it a SQLite
    snapshot is for candidate discovery only and cannot pass delivery.
    """
    _validate_query(query)
    bounded_text(actor, 'identity_actor', 128)
    bounded_text(ontology_id, 'ontology_id', 256)
    if type(max_scan) is not int or not 1 <= max_scan <= 4096:
        raise ValueError('invalid_entity_scan_limit')
    if (type(requests) is not tuple or len(requests) != 2
            or any(type(r) is not EntityEventRequest for r in requests)):
        raise ValueError('two_entity_event_requests_required')
    activation = await catalog.active(query.scope, ontology_id)
    _validate_activation(activation, ontology_id)
    index_id = await store.index_identity()
    bounded_text(index_id, 'ontology_index_id', 256)
    refs = sorted({ref for req in requests for ref in req.references})
    source_binding = None
    if backend is not None and type(store) is not SQLiteOntologyStore:
        raise ValueError("sqlite_identity_store_required")
    if type(store) is SQLiteOntologyStore:
        from .sqlite_identity_guard import read_candidates

        args = (store, query.scope, ontology_id, activation.version, refs, max_scan)
        if backend is None:
            results, source_binding = await asyncio.to_thread(read_candidates, *args)
        else:
            from .evidence_research_adapters import SQLiteResearchBackend

            if (type(backend) is not SQLiteResearchBackend
                    or getattr(backend, "bound_scope", query.scope) != query.scope):
                raise ValueError("identity_backend_scope_mismatch")
            async with backend.serving_access(query.scope):
                results, source_binding = await asyncio.to_thread(
                    read_candidates, *args, repository=backend.repository,
                )
    else:
        results = []
        for ref in refs:
            candidates = await store.find_entity_candidates(
                query.scope, ref, ontology_id=ontology_id,
                ontology_version=activation.version, max_scan=max_scan,
            )
            # SQL collations may differ across backends. Canonicalize ordering, not
            # membership: duplicate/malformed IDs still fail snapshot validation.
            if (type(candidates) is not OntologyEntityCandidates
                    or type(candidates.entity_ids) is not tuple
                    or len(candidates.entity_ids) > max_scan
                    or any(type(entity_id) is not str for entity_id in candidates.entity_ids)):
                raise ValueError('invalid_scoped_entity_candidates')
            results.append((ref, replace(candidates, entity_ids=tuple(sorted(candidates.entity_ids)))))
    if await store.index_identity() != index_id or await catalog.active(query.scope, ontology_id) != activation:
        raise ValueError('ontology_changed_during_lookup')
    return IdentitySnapshot(query, actor, ontology_id, activation, index_id,
                            requests, tuple(results), max_scan, source_binding)


@dataclass(frozen=True, slots=True)
class HostIdentityReview:
    """Explicit trusted review of both event identities; no self-issued model proof.

    review_id is a reference to a host review, not an authenticity certificate.
    Even a single candidate requires independent semantic review.
    """
    snapshot_fingerprint: str
    selected_entity_ids: tuple[str, str]
    review_id: str

    def __post_init__(self):
        _hash(self.snapshot_fingerprint, 'identity_snapshot_digest')
        if type(self.selected_entity_ids) is not tuple or len(self.selected_entity_ids) != 2:
            raise ValueError('two_reviewed_entity_ids_required')
        for entity_id in self.selected_entity_ids:
            bounded_text(entity_id, 'reviewed_entity_id', 128)
        bounded_text(self.review_id, 'identity_review_id', 128)


def _review_binding(review):
    # Includes the reviewed candidate set, actor, query and host review ID.
    return digest((POLICY, asdict(review)))


def _reviewed_operands(snapshot, review):
    if (type(snapshot) is not IdentitySnapshot or type(review) is not HostIdentityReview
            or review.snapshot_fingerprint != snapshot.fingerprint):
        raise ValueError('identity_review_binding_mismatch')
    operands = []
    for i, (request, selected) in enumerate(zip(snapshot.requests, review.selected_entity_ids)):
        status, ids = snapshot.endpoint(i)
        if status not in ('candidate', 'ambiguous') or selected not in ids:
            raise ValueError('unresolved_identity_endpoint')
        operands.append(EventDateOperand(selected, request.event_id, request.search_text))
    return tuple(operands)


@dataclass(frozen=True, slots=True)
class ReviewedDayJoin:
    snapshot: IdentitySnapshot
    review: HostIdentityReview
    plan: TemporalJoinPlan

    def __post_init__(self):
        operands = _reviewed_operands(self.snapshot, self.review)
        if (type(self.plan) is not TemporalJoinPlan
                or self.plan.contract.identity_review_sha256 != _review_binding(self.review)
                or self.plan.contract.query != self.snapshot.query
                or self.plan.contract.actor != self.snapshot.actor
                or (self.plan.first, self.plan.second) != operands):
            raise ValueError('reviewed_day_join_mismatch')

    @property
    def fingerprint(self):
        return digest((POLICY, self.snapshot.fingerprint, asdict(self.review),
                       self.plan.contract.fingerprint))


def compile_reviewed_day_join(snapshot, review, *, operation='elapsed_days', limits=None):
    first, second = _reviewed_operands(snapshot, review)
    plan = compile_day_join(snapshot.query, first, second, operation=operation,
                            actor=snapshot.actor, limits=limits)
    bound = replace(plan.contract, identity_review_sha256=_review_binding(review))
    return ReviewedDayJoin(snapshot, review, replace(plan, contract=bound))


async def identity_snapshot_is_current(snapshot, *, catalog, store, backend=None):
    if type(snapshot) is not IdentitySnapshot:
        raise ValueError('typed_identity_snapshot_required')
    current = await read_identity_snapshot(snapshot.query, snapshot.requests,
                                           actor=snapshot.actor, ontology_id=snapshot.ontology_id,
                                           catalog=catalog, store=store, max_scan=snapshot.max_scan,
                                           backend=backend)
    return current == snapshot


class ReviewedDayJoinReader:
    """Deterministic reader + temporal resolver for this narrow host-verified path.

    The synchronous witness provider must be local, deterministic, side-effect
    free, bounded, and return all reviewed bindings for delivered records only.
    It must independently establish that each cited date describes the selected
    event. This adapter neither infers those semantics nor uses model text.
    The early lookup is advisory. The compiled contract also requires a
    backend that verifies this review at the final source check. When wrapping
    resolve, pass this reader as identity_reader to EvidenceResearchLoop.
    """
    def __init__(self, reviewed, witness_provider, *, catalog, store, backend=None):
        if type(reviewed) is not ReviewedDayJoin or not callable(witness_provider):
            raise ValueError('reviewed_join_and_witness_provider_required')
        self.reviewed = reviewed
        self.witness_provider = witness_provider
        self.catalog, self.store, self.backend = catalog, store, backend

    def _assessment(self, contract, records):
        plan = self.reviewed.plan
        if type(contract) is not QueryContract or contract.fingerprint != plan.contract.fingerprint:
            raise ValueError('identity_query_binding_mismatch')
        if (type(records) is not tuple or len(records) > contract.limits.max_evidence_items
                or any(type(r) is not EvidenceRecord for r in records)):
            raise ValueError('invalid_identity_reader_records')
        witnesses = self.witness_provider(plan, records)
        assessed = assess_day_join(plan, contract, records, witnesses)
        # A contradictory/invalid annotation cannot be treated as ordinary
        # missing evidence or silently discarded in favor of a different date.
        if assessed.status not in ('resolved', 'insufficient'):
            raise ValueError('host_day_join_' + assessed.status)
        return assessed, witnesses

    async def __call__(self, contract, records, allowance):
        # The existing loop conservatively reserves one model call for readers.
        # No actual model invocation occurs in this deterministic adapter.
        if type(allowance) is not CallAllowance or allowance.max_model_calls not in (0, 1):
            raise ValueError('invalid_identity_reader_allowance')
        assessed, witnesses = self._assessment(contract, records)
        plan = self.reviewed.plan
        supports, gaps = [], []
        for rid, _ in plan.operands:
            keys = tuple(sorted({w.evidence_key for w in witnesses if w.requirement_id == rid}))
            if keys:
                supports.append(EvidenceUse(rid, keys))
            else:
                gaps.append(EvidenceGap(rid))
        if assessed.resolution is not None:
            supports.append(EvidenceUse(plan.relation_id, assessed.resolution.evidence_keys))
        # Existing _render renders the TemporalResolution, not this prose.
        return ReaderAssessment('', tuple(supports), tuple(gaps))

    async def resolve(self, contract, records, allowance):
        if type(allowance) is not CallAllowance or allowance.max_model_calls != 0:
            raise ValueError('model_free_temporal_allowance_required')
        if type(contract) is not QueryContract or contract.fingerprint != self.reviewed.plan.contract.fingerprint:
            raise ValueError('identity_query_binding_mismatch')
        if not await identity_snapshot_is_current(
            self.reviewed.snapshot, catalog=self.catalog, store=self.store, backend=self.backend,
        ):
            raise ValueError('identity_snapshot_changed')
        assessed, _ = self._assessment(contract, records)
        return (assessed.resolution,) if assessed.resolution is not None else ()
