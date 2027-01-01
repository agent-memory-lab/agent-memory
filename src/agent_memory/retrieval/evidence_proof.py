"""Request-local lineage for a guarded, host-declared evidence graph.

A delivery observation is NOT a reusable QuestionCertificate. Open recall does
not establish a complete query frontier. These digests are structural integrity
bindings supplied by a trusted runtime, not signatures, semantic entailment,
or an independent authorization authority. All hashes remain governed data.
"""
from dataclasses import asdict, dataclass
from hashlib import sha256

from .evidence_research_contracts import (
    EvidenceRecord, QueryContract, ResearchResult, TemporalResolution, bounded_text, digest,
)
from .requirement_graph import EvidenceRequirementGraph


def validate_proof_digest(value):
    if type(value) is not str or len(value) != 64 or any(c not in '0123456789abcdef' for c in value):
        raise ValueError('invalid_proof_digest')


def _hashes(values, maximum, *, empty=False):
    if type(values) is not tuple or not (0 if empty else 1) <= len(values) <= maximum:
        raise ValueError('invalid_proof_digest_set')
    for value in values:
        validate_proof_digest(value)
    if len(set(values)) != len(values):
        raise ValueError('duplicate_proof_digest')


def record_refs(records):
    """Exact record-version references, without copying the evidence body."""
    if type(records) is not tuple or len(records) > 100:
        raise ValueError('invalid_proof_records')
    refs = {}
    for record in records:
        if type(record) is not EvidenceRecord:
            raise ValueError('invalid_proof_record')
        validate_proof_digest(record.key)
        if type(record.text) is not str or sha256(record.text.encode()).hexdigest() != record.text_sha256:
            raise ValueError('proof_record_body_mismatch')
        if record.key in refs:
            raise ValueError('duplicate_proof_record')
        refs[record.key] = digest(asdict(record))
    return tuple(sorted(refs.items()))


def input_digest(records):
    """Include order because the actual sequence of inputs can affect inference."""
    by_key = dict(record_refs(records))
    return digest(tuple((record.key, by_key[record.key]) for record in records))


@dataclass(frozen=True, slots=True)
class RequirementProof:
    requirement_id: str
    parents: tuple[str, ...]
    evidence_keys: tuple[str, ...]
    resolution_sha256: str | None = None
    resolution_keys: tuple[str, ...] = ()

    def __post_init__(self):
        bounded_text(self.requirement_id, 'proof_requirement_id', 128)
        if type(self.parents) is not tuple or len(self.parents) > 15:
            raise ValueError('invalid_proof_parents')
        for parent in self.parents:
            bounded_text(parent, 'proof_parent', 128)
        if self.requirement_id in self.parents or tuple(sorted(set(self.parents))) != self.parents:
            raise ValueError('invalid_proof_parents')
        _hashes(self.evidence_keys, 100)
        _hashes(self.resolution_keys, 32, empty=True)
        if tuple(sorted(self.evidence_keys)) != self.evidence_keys or tuple(sorted(self.resolution_keys)) != self.resolution_keys:
            raise ValueError('noncanonical_proof_keys')
        if self.resolution_sha256 is not None:
            validate_proof_digest(self.resolution_sha256)
            if not self.resolution_keys or not set(self.resolution_keys) <= set(self.evidence_keys):
                raise ValueError('invalid_proof_resolution_keys')
        elif self.parents or self.resolution_keys:
            raise ValueError('derived_proof_requires_resolution')


@dataclass(frozen=True, slots=True)
class EvidenceProofGraph:
    contract_fingerprint: str
    graph_fingerprint: str
    host_context_sha256: str
    answer_sha256: str
    nodes: tuple[RequirementProof, ...]
    processing_refs: tuple[tuple[str, str], ...]
    reader_input_digests: tuple[str, ...]

    def __post_init__(self):
        for value in (self.contract_fingerprint, self.graph_fingerprint,
                      self.host_context_sha256, self.answer_sha256):
            validate_proof_digest(value)
        if (type(self.nodes) is not tuple or not 1 <= len(self.nodes) <= 16
                or any(type(node) is not RequirementProof for node in self.nodes)):
            raise ValueError('bounded_proof_nodes_required')
        ids = tuple(node.requirement_id for node in self.nodes)
        if tuple(sorted(set(ids))) != ids:
            raise ValueError('noncanonical_proof_nodes')
        if type(self.processing_refs) is not tuple or not 1 <= len(self.processing_refs) <= 100:
            raise ValueError('bounded_proof_inputs_required')
        for ref in self.processing_refs:
            if type(ref) is not tuple or len(ref) != 2:
                raise ValueError('invalid_proof_input')
            validate_proof_digest(ref[0])
            validate_proof_digest(ref[1])
        keys = tuple(ref[0] for ref in self.processing_refs)
        if tuple(sorted(set(keys))) != keys:
            raise ValueError('noncanonical_proof_inputs')
        # A Reader can legitimately receive the same evidence in two rounds.
        if type(self.reader_input_digests) is not tuple or not 1 <= len(self.reader_input_digests) <= 8:
            raise ValueError('bounded_proof_reader_history_required')
        for value in self.reader_input_digests:
            validate_proof_digest(value)
        by_id = {n.requirement_id: n for n in self.nodes}
        graph = EvidenceRequirementGraph(self.contract_fingerprint, tuple(
            (n.requirement_id, n.parents) for n in self.nodes if n.parents
        ))
        if graph.fingerprint != self.graph_fingerprint:
            raise ValueError('proof_graph_binding_mismatch')
        for node in self.nodes:
            if not set(node.evidence_keys) <= set(keys) or any(p not in by_id for p in node.parents):
                raise ValueError('unknown_proof_dependency')
            inherited = {key for p in node.parents for key in by_id[p].evidence_keys}
            if not inherited <= set(node.resolution_keys):
                raise ValueError('proof_dependency_not_closed')

    @property
    def support_sha256(self):
        return digest(tuple(asdict(n) for n in self.nodes))

    @property
    def processing_sha256(self):
        return digest((self.processing_refs, self.reader_input_digests))

    @property
    def fingerprint(self):
        return digest(('evidence-proof-graph/1', asdict(self)))


@dataclass(frozen=True, slots=True)
class DeliveryObservation:
    """One successful final guard observation; no assertion about a future read."""
    proof_fingerprint: str
    attempt_id: str
    guard_call_id: str
    validated_records_sha256: str

    def __post_init__(self):
        for value in (self.proof_fingerprint, self.guard_call_id, self.validated_records_sha256):
            validate_proof_digest(value)
        bounded_text(self.attempt_id, 'proof_attempt_id', 128)

    @property
    def fingerprint(self):
        return digest(('delivery-observation/1', asdict(self)))

    @property
    def reusable_without_reexecution(self):
        return False


@dataclass(frozen=True, slots=True)
class ResearchProof:
    content: EvidenceProofGraph
    validation: DeliveryObservation

    def __post_init__(self):
        if (type(self.content) is not EvidenceProofGraph or type(self.validation) is not DeliveryObservation
                or self.validation.proof_fingerprint != self.content.fingerprint
                or self.validation.validated_records_sha256 != digest(self.content.processing_refs)):
            raise ValueError('proof_observation_binding_mismatch')


@dataclass(frozen=True, slots=True)
class ProvenResearchResult(ResearchResult):
    """Only the opt-in successful proof path returns this extension."""
    proof: ResearchProof | None = None

    def __post_init__(self):
        validate_proven_result(self)


def validate_proven_result(result):
    """Check structure, not authenticity, semantic truth, or present permission."""
    if (type(result) is not ProvenResearchResult or result.status != 'answered'
            or type(result.proof) is not ResearchProof or type(result.answer) is not str
            or not result.answer.strip() or result.missing_requirements or result.coverage_receipts
            or result.entailment_verified is not False):
        raise ValueError('complete_proven_result_required')
    proof = result.proof
    if (sha256(result.answer.encode()).hexdigest() != proof.content.answer_sha256
            or record_refs(result.evidence) != proof.content.processing_refs
            or proof.validation.guard_call_id != digest((proof.content.contract_fingerprint,
                    proof.validation.attempt_id, result.calls, 'final_guard'))
            or len(tuple(e for e in result.events if e.stage == 'final_guard'
                         and e.outcome == 'completed' and e.call_id == proof.validation.guard_call_id)) != 1):
        raise ValueError('proof_result_binding_mismatch')


def build_research_proof(contract, graph, host_context_sha256, *, answer, records,
                         support, temporal, reader_input_digests, attempt_id, guard_call_id):
    """Called synchronously only after the runtime's last successful guard."""
    if type(contract) is not QueryContract or type(graph) is not EvidenceRequirementGraph:
        raise ValueError('typed_proof_contract_required')
    graph.validate_contract(contract)
    reqs = {r.id: r for r in contract.requirements}
    expected_temporal = {r.id for r in reqs.values() if r.kind == 'temporal'}
    if (set(support) != set(reqs) or set(temporal) != expected_temporal
            or graph.propagate_missing(contract, (), support, temporal)):
        raise ValueError('proof_requirements_not_closed')
    edges = dict(graph.dependencies)
    nodes = []
    for rid in sorted(reqs):
        resolution = temporal.get(rid)
        if rid in expected_temporal and (type(resolution) is not TemporalResolution
                or resolution.requirement_id != rid or resolution.precision != reqs[rid].precision
                or resolution.approximate and not contract.allow_approximate):
            raise ValueError('proof_temporal_mismatch')
        resolution_keys = tuple(sorted(resolution.evidence_keys)) if resolution else ()
        # Evidence references are sets. Preserve actual input order separately;
        # reordering equivalent support references is not a semantic change.
        resolution_sha256 = digest({**asdict(resolution), 'evidence_keys': resolution_keys}) if resolution else None
        nodes.append(RequirementProof(rid, edges.get(rid, ()), tuple(sorted(support[rid])),
                                      resolution_sha256, resolution_keys))
    refs = record_refs(records)
    content = EvidenceProofGraph(contract.fingerprint, graph.fingerprint, host_context_sha256,
                                 sha256(answer.encode()).hexdigest(), tuple(nodes), refs,
                                 tuple(reader_input_digests))
    return ResearchProof(content, DeliveryObservation(content.fingerprint, attempt_id,
                                                      guard_call_id, digest(refs)))


@dataclass(frozen=True, slots=True)
class ProofComparison:
    disposition: str
    answer_unchanged: bool
    support_unchanged: bool
    processing_unchanged: bool

    @property
    def reusable_without_reexecution(self):
        return False


def compare_proven_results(previous, current):
    """Deduplication hint AFTER two executions, never a cache authorization.

    Full query/graph/host-context bindings must agree. An unchanged answer text
    cannot hide a changed support or processing set. No Top-K completeness
    certificate is invented; V7's registered-question runtime owns that policy.
    """
    validate_proven_result(previous)
    if type(current) is not ProvenResearchResult:
        return ProofComparison('invalidate_unproven', False, False, False)
    validate_proven_result(current)
    p, c = previous.proof.content, current.proof.content
    if (p.contract_fingerprint, p.graph_fingerprint, p.host_context_sha256) != (
            c.contract_fingerprint, c.graph_fingerprint, c.host_context_sha256):
        return ProofComparison('recompute_context_changed', False, False, False)
    same = (p.answer_sha256 == c.answer_sha256, p.support_sha256 == c.support_sha256,
            p.processing_sha256 == c.processing_sha256)
    if previous.proof.validation == current.proof.validation:
        disposition = 'same_observation'
    elif previous.proof.validation.attempt_id == current.proof.validation.attempt_id:
        disposition = 'invalid_reused_attempt'
    elif not same[0]:
        disposition = 'content_changed'
    elif not same[1]:
        disposition = 'support_changed'
    elif not same[2]:
        disposition = 'processing_changed'
    else:
        disposition = 'proof_only_after_reexecution'
    return ProofComparison(disposition, *same)
