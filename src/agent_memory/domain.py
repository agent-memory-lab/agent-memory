from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from hashlib import sha256
from json import dumps
from typing import Any
from uuid import uuid4

from .extraction_result import ExtractionDiagnostic
from .fact_qualification import EVIDENCE_FIELDS, FieldEvidence, normalize_qualifiers

PROTOCOL_VERSION = "0.1"
SCHEMA_VERSION = 2


def utc_now() -> datetime:
    return datetime.now(UTC)


def canonical_json(value: Any) -> str:
    return dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), default=str)


class ScopeLevel(StrEnum):
    TENANT = "tenant"
    USER = "user"
    AGENT = "agent"
    WORKSPACE = "workspace"
    SESSION = "session"


class ClaimStatus(StrEnum):
    CANDIDATE = "candidate"
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    ARCHIVED = "archived"
    REJECTED = "rejected"


class ArtifactStatus(StrEnum):
    CANDIDATE = "candidate"
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    ARCHIVED = "archived"
    RETIRED = "retired"


class MemoryKind(StrEnum):
    EVENT = "event"
    CLAIM = "claim"
    BLOCK = "block"
    EPISODE = "episode"
    PROCEDURE = "procedure"
    LATENT_REFERENCE = "latent_reference"


class MemoryChannel(StrEnum):
    SEMANTIC = "semantic"
    EPISODIC = "episodic"
    PROCEDURAL = "procedural"


class ForgetMode(StrEnum):
    ARCHIVE = "archive"
    ERASE = "erase"


class ProposalStatus(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    CONFLICT = "conflict"


class ClaimProposalOperation(StrEnum):
    UPSERT = "upsert"
    MERGE = "merge"
    SUPERSEDE = "supersede"
    CONFLICT = "conflict"


class FeedbackStatus(StrEnum):
    ACCEPTED = "accepted"
    PENDING = "pending"
    SUPERSEDED = "superseded"
    EXPIRED = "expired"
    INVALIDATED = "invalidated"


class MemoryUsage(StrEnum):
    CONFIRMED = "confirmed"
    NONE = "none"
    UNKNOWN = "unknown"


class OutcomeStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class MemoryScope:
    tenant_id: str
    namespace: str = "default"
    user_id: str | None = None
    agent_id: str | None = None
    workspace_id: str | None = None
    session_id: str | None = None

    def __post_init__(self) -> None:
        if not self.tenant_id.strip():
            raise ValueError("tenant_id must not be empty")
        if not self.namespace.strip():
            raise ValueError("namespace must not be empty")

    def project(self, level: ScopeLevel) -> MemoryScope:
        if level == ScopeLevel.TENANT:
            return MemoryScope(self.tenant_id, self.namespace)
        if level == ScopeLevel.USER:
            if not self.user_id:
                raise ValueError("user_id is required for user-scoped memory")
            return MemoryScope(self.tenant_id, self.namespace, self.user_id)
        if level == ScopeLevel.AGENT:
            if not self.agent_id:
                raise ValueError("agent_id is required for agent-scoped memory")
            return MemoryScope(self.tenant_id, self.namespace, self.user_id, self.agent_id)
        if level == ScopeLevel.WORKSPACE:
            if not self.workspace_id:
                raise ValueError("workspace_id is required for workspace-scoped memory")
            return MemoryScope(
                self.tenant_id,
                self.namespace,
                self.user_id,
                self.agent_id,
                self.workspace_id,
            )
        if not self.session_id:
            raise ValueError("session_id is required for session-scoped memory")
        return self

    def partition_key(self) -> str:
        return sha256(canonical_json(asdict(self)).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class Provenance:
    source_event_ids: tuple[str, ...] = ()
    extractor: str = "deterministic"
    provider: str = "local"
    model: str | None = None
    prompt_version: str | None = None
    source_uri: str | None = None
    created_at: datetime = field(default_factory=utc_now)


@dataclass(frozen=True, slots=True)
class MemoryEvent:
    scope: MemoryScope
    event_type: str
    content: str
    id: str = field(default_factory=lambda: str(uuid4()))
    metadata: Mapping[str, Any] = field(default_factory=dict)
    occurred_at: datetime = field(default_factory=utc_now)
    ingested_at: datetime = field(default_factory=utc_now)
    idempotency_key: str | None = None
    actor: str = "agent"
    source_uri: str | None = None
    sensitivity: str = "internal"
    retention_class: str = "standard"
    schema_version: int = SCHEMA_VERSION
    content_hash: str = ""

    def __post_init__(self) -> None:
        if not self.event_type.strip():
            raise ValueError("event_type must not be empty")
        if self.schema_version < 1:
            raise ValueError("schema_version must be positive")
        if not self.content_hash:
            payload = f"{self.event_type}:{self.content}:{canonical_json(self.metadata)}"
            object.__setattr__(self, "content_hash", sha256(payload.encode("utf-8")).hexdigest())


@dataclass(frozen=True, slots=True)
class ClaimDraft:
    key: str
    value: Any
    text: str
    confidence: float = 1.0
    importance: float = 0.5
    scope_level: ScopeLevel = ScopeLevel.SESSION
    valid_from: datetime | None = None
    provenance: Provenance | None = None
    valid_to: datetime | None = None
    corrects_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("valid_from", "valid_to"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, datetime) or value.utcoffset() is None):
                raise ValueError(f"{name} must include a timezone")
        if self.valid_from is not None and self.valid_to is not None:
            if self.valid_to <= self.valid_from:
                raise ValueError("valid_to must be after valid_from")
        if self.corrects_id is not None and (
            not isinstance(self.corrects_id, str) or not 1 <= len(self.corrects_id) <= 128
        ):
            raise ValueError("corrects_id must be a bounded claim ID")
        if not self.key.strip() or not self.text.strip():
            raise ValueError("claim key and text must not be empty")
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0 and 1")
        if not 0.0 <= self.importance <= 1.0:
            raise ValueError("importance must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class Claim:
    id: str
    scope: MemoryScope
    key: str
    value: Any
    text: str
    confidence: float
    importance: float
    status: ClaimStatus
    provenance: Provenance
    valid_from: datetime
    created_at: datetime
    version: int = 1
    valid_to: datetime | None = None
    supersedes: str | None = None
    superseded_by: str | None = None
    corrects_id: str | None = None
    system_from: datetime | None = None
    system_to: datetime | None = None


@dataclass(frozen=True, slots=True)
class StateDelta:
    id: str
    scope: MemoryScope
    key: str
    operation: str
    source_event_id: str
    current_claim_id: str
    previous_claim_id: str | None = None
    created_at: datetime = field(default_factory=utc_now)


@dataclass(frozen=True, slots=True)
class Episode:
    scope: MemoryScope
    observation: str
    action: str
    outcome: str
    lesson: str
    id: str = field(default_factory=lambda: str(uuid4()))
    quality: float = 0.5
    status: ArtifactStatus = ArtifactStatus.CANDIDATE
    provenance: Provenance = field(default_factory=Provenance)
    outcome_status: OutcomeStatus = OutcomeStatus.UNKNOWN
    run_id: str | None = None
    decision_ids: tuple[str, ...] = ()
    outcome_ids: tuple[str, ...] = ()
    retrieval_trace_ids: tuple[str, ...] = ()
    used_memory_ids: tuple[str, ...] = ()
    occurred_at: datetime = field(default_factory=utc_now)
    version: int = 1

    def __post_init__(self) -> None:
        if not 0.0 <= self.quality <= 1.0:
            raise ValueError("episode quality must be between 0 and 1")
        if self.version < 1:
            raise ValueError("episode version must be positive")
        object.__setattr__(self, "outcome_status", OutcomeStatus(self.outcome_status))


@dataclass(frozen=True, slots=True)
class Procedure:
    scope: MemoryScope
    name: str
    trigger: str
    steps: tuple[str, ...]
    success_conditions: tuple[str, ...]
    id: str = field(default_factory=lambda: str(uuid4()))
    failure_patterns: tuple[str, ...] = ()
    applicability_conditions: tuple[str, ...] = ()
    counterexample_episode_ids: tuple[str, ...] = ()
    source_episode_ids: tuple[str, ...] = ()
    extractor_version: str = "legacy"
    evidence_start_at: datetime | None = None
    evidence_end_at: datetime | None = None
    reward_definition_id: str | None = None
    reward_formula_version: str | None = None
    status: ArtifactStatus = ArtifactStatus.CANDIDATE
    provenance: Provenance = field(default_factory=Provenance)
    version: int = 1
    created_at: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        if self.version < 1:
            raise ValueError("procedure version must be positive")
        if not self.extractor_version.strip():
            raise ValueError("procedure extractor_version must not be empty")
        for field_name, value in (
            ("evidence_start_at", self.evidence_start_at),
            ("evidence_end_at", self.evidence_end_at),
        ):
            if value is not None and (not isinstance(value, datetime) or value.utcoffset() is None):
                raise ValueError(f"procedure {field_name} must include a timezone")
        if (
            self.evidence_start_at is not None
            and self.evidence_end_at is not None
            and self.evidence_start_at > self.evidence_end_at
        ):
            raise ValueError("procedure evidence time range is invalid")
        if not self.applicability_conditions and self.trigger.strip():
            object.__setattr__(self, "applicability_conditions", (self.trigger,))


@dataclass(frozen=True, slots=True)
class ProcedureInductionRejection:
    group_key: str
    reason: str
    episode_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.group_key.strip() or not self.reason.strip():
            raise ValueError("procedure induction rejection requires group_key and reason")


@dataclass(frozen=True, slots=True)
class MemoryBlock:
    """A compact, evidence-backed memory unit managed independently by an agent."""

    scope: MemoryScope
    title: str
    content: str
    event_ids: tuple[str, ...]
    id: str = field(default_factory=lambda: str(uuid4()))
    channel: MemoryChannel = MemoryChannel.SEMANTIC
    token_budget: int = 256
    status: ArtifactStatus = ArtifactStatus.ACTIVE
    metadata: Mapping[str, Any] = field(default_factory=dict)
    provenance: Provenance = field(default_factory=Provenance)
    version: int = 1
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    # None is an update command omission; stored blocks always contain a tuple.
    source_claim_ids: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if not self.title.strip() or not self.content.strip():
            raise ValueError("memory block title and content must not be empty")
        if not self.event_ids:
            raise ValueError("memory block requires source event evidence")
        if not 16 <= self.token_budget <= 4096:
            raise ValueError("memory block token_budget must be between 16 and 4096")
        if self.version < 1:
            raise ValueError("memory block version must be positive")
        if self.source_claim_ids is None:
            return
        if (
            not isinstance(self.source_claim_ids, (tuple, list))
            or len(self.source_claim_ids) > 256
            or any(not isinstance(identity, str) or not 1 <= len(identity) <= 128
                   for identity in self.source_claim_ids)
        ):
            raise ValueError("memory block source_claim_ids must be bounded claim IDs")
        object.__setattr__(self, "source_claim_ids", tuple(dict.fromkeys(self.source_claim_ids)))


@dataclass(frozen=True, slots=True)
class PolicyDecisionDetails:
    """Bounded machine-readable reasons; no source bodies or model responses."""

    stage: str
    reasons: tuple[str, ...]
    input_versions: tuple[str, ...]
    evidence_references: tuple[str, ...] = ()
    cost_references: tuple[str, ...] = ()
    outcome: str = "proposed"
    model_version: str | None = None
    measurements: tuple[tuple[str, int | None], ...] = ()
    schema: str = "policy-decision/1"

    def __post_init__(self) -> None:
        if self.schema != "policy-decision/1" or self.stage not in {
            "storage", "verification", "retrieval", "packing", "refresh", "evolution",
            "compression",
        }:
            raise ValueError("invalid policy decision stage or schema")
        if self.outcome not in {"proposed", "applied", "rejected", "failed", "skipped"}:
            raise ValueError("invalid policy decision outcome")

        def code(value):
            return (type(value) is str and 1 <= len(value) <= 128
                    and all(c.isascii() and (c.isalnum() or c in "_.:/-") for c in value))

        reasons = tuple(self.reasons)
        if len(reasons) > 32 or len(set(reasons)) != len(reasons) or any(
            not code(value) for value in reasons
        ):
            raise ValueError("bounded policy reason codes required")
        object.__setattr__(self, "reasons", reasons)
        for name in ("input_versions", "evidence_references", "cost_references"):
            values = tuple(getattr(self, name))
            if len(values) > 128 or len(set(values)) != len(values) or any(
                type(v) is not str or len(v) != 64 or any(c not in "0123456789abcdef" for c in v)
                for v in values
            ):
                raise ValueError("bounded unique SHA256 policy references required")
            object.__setattr__(self, name, values)
        if self.model_version is not None and not code(self.model_version):
            raise ValueError("bounded policy model version required")
        values = tuple(tuple(pair) for pair in self.measurements)
        if len(values) > 64 or any(len(pair) != 2 for pair in values):
            raise ValueError("bounded policy measurements required")
        if len({pair[0] for pair in values}) != len(values) or any(
            not code(name) or (value is not None and (
                type(value) is not int or not -(2**63 - 1) <= value <= 2**63 - 1
            )) for name, value in values
        ):
            raise ValueError("policy measurements require codes and finite integer units")
        object.__setattr__(self, "measurements", values)


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    scope: MemoryScope
    action: str
    memory_ids: tuple[str, ...]
    id: str = field(default_factory=lambda: str(uuid4()))
    procedure_ids: tuple[str, ...] = ()
    policy_version: str = "trusted-default"
    context_hash: str = ""
    run_id: str | None = None
    bundle_id: str | None = None
    memory_usage: MemoryUsage = MemoryUsage.UNKNOWN
    idempotency_key: str | None = None
    corrects_id: str | None = None
    feedback_status: FeedbackStatus = FeedbackStatus.ACCEPTED
    created_at: datetime = field(default_factory=utc_now)
    policy_details: PolicyDecisionDetails | Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if isinstance(self.policy_details, Mapping):
            object.__setattr__(self, "policy_details", PolicyDecisionDetails(**self.policy_details))
        if (self.policy_details is not None
                and type(self.policy_details) is not PolicyDecisionDetails):
            raise ValueError("typed policy decision details required")
        if not self.action.strip() or not self.policy_version.strip():
            raise ValueError("decision action and policy_version are required")
        if self.memory_usage == MemoryUsage.CONFIRMED and not self.memory_ids:
            raise ValueError("confirmed memory usage requires memory_ids")
        if self.memory_usage == MemoryUsage.NONE and self.memory_ids:
            raise ValueError("memory_usage none cannot include memory_ids")


@dataclass(frozen=True, slots=True)
class OutcomeEvent:
    scope: MemoryScope
    decision_id: str
    outcome: str
    success: bool | None
    id: str = field(default_factory=lambda: str(uuid4()))
    score: float | None = None
    metrics: Mapping[str, float] = field(default_factory=dict)
    run_id: str | None = None
    termination_reason: str | None = None
    outcome_status: OutcomeStatus | None = None
    idempotency_key: str | None = None
    corrects_id: str | None = None
    feedback_status: FeedbackStatus = FeedbackStatus.ACCEPTED
    expires_at: datetime | None = None
    occurred_at: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        if not self.decision_id.strip() or not self.outcome.strip():
            raise ValueError("outcome decision_id and outcome are required")
        if self.score is not None and not 0.0 <= self.score <= 1.0:
            raise ValueError("outcome score must be between 0 and 1")
        if self.outcome_status is None:
            inferred = (
                OutcomeStatus.UNKNOWN
                if self.success is None
                else OutcomeStatus.SUCCEEDED
                if self.success
                else OutcomeStatus.FAILED
            )
            object.__setattr__(self, "outcome_status", inferred)
        if self.outcome_status == OutcomeStatus.SUCCEEDED and self.success is not True:
            raise ValueError("succeeded outcome requires success=True")
        if self.outcome_status == OutcomeStatus.FAILED and self.success is not False:
            raise ValueError("failed outcome requires success=False")
        if self.outcome_status in {
            OutcomeStatus.CANCELLED,
            OutcomeStatus.TIMED_OUT,
            OutcomeStatus.UNKNOWN,
        } and self.success is not None:
            raise ValueError("cancelled, timed_out, and unknown outcomes require success=None")


@dataclass(frozen=True, slots=True)
class EvaluationRecord:
    scope: MemoryScope
    outcome_id: str
    evaluator_id: str
    evaluator_version: str
    rubric_id: str
    rubric_version: str
    metrics: Mapping[str, float]
    evidence_digest: str
    id: str = field(default_factory=lambda: str(uuid4()))
    idempotency_key: str | None = None
    corrects_id: str | None = None
    feedback_status: FeedbackStatus = FeedbackStatus.ACCEPTED
    expires_at: datetime | None = None
    created_at: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        required = (
            self.outcome_id,
            self.evaluator_id,
            self.evaluator_version,
            self.rubric_id,
            self.rubric_version,
            self.evidence_digest,
        )
        if not all(value.strip() for value in required):
            raise ValueError("evaluation provenance and outcome reference are required")


@dataclass(frozen=True, slots=True)
class RewardSignal:
    scope: MemoryScope
    outcome_id: str
    value: float
    formula_version: str
    id: str = field(default_factory=lambda: str(uuid4()))
    components: Mapping[str, float] = field(default_factory=dict)
    evaluation_id: str | None = None
    reward_definition_id: str = "legacy"
    idempotency_key: str | None = None
    corrects_id: str | None = None
    feedback_status: FeedbackStatus = FeedbackStatus.ACCEPTED
    expires_at: datetime | None = None
    created_at: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        if not self.outcome_id.strip() or not self.formula_version.strip():
            raise ValueError("reward outcome_id and formula_version are required")
        if not self.reward_definition_id.strip():
            raise ValueError("reward_definition_id is required")


@dataclass(frozen=True, slots=True)
class FeedbackReceipt:
    record_id: str
    record_type: str
    status: FeedbackStatus
    parent_id: str | None = None
    idempotency_key: str | None = None
    corrects_id: str | None = None
    expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class FeedbackPage:
    items: tuple[FeedbackReceipt, ...]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class ClaimEvidenceUpdate:
    scope: MemoryScope
    claim_id: str
    expected_version: int
    retained_source_event_ids: tuple[str, ...]
    removed_source_event_ids: tuple[str, ...] = ()
    excluded_untrusted_event_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.claim_id.strip():
            raise ValueError("claim evidence update requires a claim_id")
        if self.expected_version < 1:
            raise ValueError("claim evidence update expected_version must be positive")
        collections = (
            self.retained_source_event_ids,
            self.removed_source_event_ids,
            self.excluded_untrusted_event_ids,
        )
        if any(any(not value.strip() for value in values) for values in collections):
            raise ValueError("claim evidence update IDs must not be empty")
        combined = [value for values in collections for value in values]
        if len(combined) != len(set(combined)):
            raise ValueError("claim evidence update source sets must be disjoint")

    @property
    def invalidated(self) -> bool:
        return not self.retained_source_event_ids


@dataclass(frozen=True, slots=True)
class MemoryProposal:
    scope: MemoryScope
    key: str
    value: Any
    text: str
    source_event_ids: tuple[str, ...]
    expected_version: int
    id: str = field(default_factory=lambda: str(uuid4()))
    scope_level: ScopeLevel = ScopeLevel.SESSION
    confidence: float = 1.0
    importance: float = 0.5
    actor: str = "agent"
    operation: ClaimProposalOperation = ClaimProposalOperation.UPSERT
    valid_from: datetime | None = None
    reason: str | None = None
    created_at: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        if not self.key.strip() or not self.text.strip():
            raise ValueError("proposal key and text must not be empty")
        if not self.source_event_ids:
            raise ValueError("proposal requires source evidence")
        if self.expected_version < 0:
            raise ValueError("expected_version must be zero or greater")
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0 and 1")
        if not 0.0 <= self.importance <= 1.0:
            raise ValueError("importance must be between 0 and 1")
        object.__setattr__(self, "operation", ClaimProposalOperation(self.operation))
        if self.valid_from is not None and self.valid_from.utcoffset() is None:
            raise ValueError("proposal valid_from must include a timezone")
        if self.reason is not None and not self.reason.strip():
            raise ValueError("proposal reason must not be empty")


@dataclass(frozen=True, slots=True)
class ProposalResult:
    proposal_id: str
    status: ProposalStatus
    claim_id: str | None = None
    state_delta_id: str | None = None
    superseded_claim_id: str | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class MemoryQuery:
    scope: MemoryScope
    text: str
    limit: int = 8
    token_budget: int = 1200
    include_current_state: bool = True
    channels: tuple[MemoryChannel, ...] = (
        MemoryChannel.SEMANTIC,
        MemoryChannel.EPISODIC,
        MemoryChannel.PROCEDURAL,
    )
    request_id: str = field(default_factory=lambda: str(uuid4()))
    run_id: str | None = None
    policy_version: str = "state-first-rrf-v1"
    trace_enabled: bool = True
    valid_at: datetime | None = None
    known_at: datetime | None = None

    def __post_init__(self) -> None:
        for name in ("valid_at", "known_at"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, datetime) or value.utcoffset() is None):
                raise ValueError(f"{name} must be a timezone-aware datetime")
        if not 1 <= self.limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        if self.token_budget < 64:
            raise ValueError("token_budget must be at least 64")


@dataclass(frozen=True, slots=True)
class MemoryItem:
    id: str
    kind: MemoryKind
    text: str
    score: float
    occurred_at: datetime
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Citation:
    memory_id: str
    source_event_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MemoryCapabilities:
    current_state: bool = True
    semantic_memory: bool = True
    episodic_memory: bool = True
    procedural_memory: bool = True
    supersession: bool = True
    archive: bool = True
    legal_erase: bool = True
    decision_lineage: bool = True
    outcome_feedback: bool = True
    self_edit_proposals: bool = True
    mcp_tools: bool = True
    agent_lifecycle_adapter: bool = True
    automatic_extraction: bool = False
    memory_blocks: bool = False
    semantic_reranking: bool = False
    background_consolidation: bool = False
    graph_memory: bool = False
    latent_memory: bool = False
    learned_policy: bool = False
    policy_joint_training: bool = False
    test_time_learning: bool = False
    bitemporal_claims: bool = False
    final_delivery_guard: bool = False
    source_context: bool = False
    packing_versions: tuple[str, ...] = ()
    lossless_packing: bool = False


@dataclass(frozen=True, slots=True)
class ProviderManifest:
    name: str
    version: str
    protocol_version: str
    schema_version: int
    capabilities: MemoryCapabilities


@dataclass(frozen=True, slots=True)
class MemoryBundle:
    current_state: tuple[Claim, ...]
    relevant_memories: tuple[MemoryItem, ...]
    episodes: tuple[MemoryItem, ...]
    procedures: tuple[MemoryItem, ...]
    citations: tuple[Citation, ...]
    token_estimate: int
    retrieval_metadata: Mapping[str, Any]
    capability_snapshot: MemoryCapabilities
    bundle_id: str = field(default_factory=lambda: str(uuid4()))
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class RetrievalTrace:
    scope: MemoryScope
    request_id: str
    bundle_id: str
    returned_memory_ids: tuple[str, ...]
    returned_versions: Mapping[str, int]
    policy_version: str
    token_budget: int
    token_estimate: int
    candidate_count: int
    selected_count: int
    truncated: bool
    run_id: str | None = None
    idempotency_key: str | None = None
    feedback_status: FeedbackStatus = FeedbackStatus.ACCEPTED
    created_at: datetime = field(default_factory=utc_now)

    # Older/plugin traces need not claim they describe final authorized delivery.
    delivery_stage: str = "unspecified"

    @property
    def id(self) -> str:
        return self.bundle_id


@dataclass(frozen=True, slots=True)
class IngestResult:
    event_id: str
    claim_ids: tuple[str, ...]
    state_delta_ids: tuple[str, ...]
    duplicate: bool
    superseded_claim_ids: tuple[str, ...]
    extraction: ExtractionDiagnostic | None = None
    consolidation_status: str | None = None


@dataclass(frozen=True, slots=True)
class ForgetRequest:
    scope: MemoryScope
    memory_ids: tuple[str, ...] = ()
    all_in_scope: bool = False
    mode: ForgetMode = ForgetMode.ARCHIVE

    def __post_init__(self) -> None:
        if type(self.all_in_scope) is not bool:
            raise ValueError("all_in_scope must be a boolean")
        if not isinstance(self.memory_ids, (list, tuple)):
            raise ValueError("memory_ids must be a list or tuple of strings")
        ids = tuple(self.memory_ids)
        if any(not isinstance(memory_id, str) for memory_id in ids):
            raise ValueError("memory_ids must contain only strings")
        object.__setattr__(self, "memory_ids", ids)
        if not self.memory_ids and not self.all_in_scope:
            raise ValueError("memory_ids or all_in_scope is required")
        if self.memory_ids and self.all_in_scope:
            raise ValueError("provide either memory_ids or all_in_scope=true, not both")


@dataclass(frozen=True, slots=True)
class ForgetResult:
    affected_events: int
    affected_claims: int
    affected_artifacts: int
    mode: ForgetMode


def _atom_string(value: Any, name: str, limit: int, *, allow_empty: bool = False) -> None:
    if not isinstance(value, str) or len(value) > limit or (
        not allow_empty and not value.strip()
    ):
        raise ValueError(f"{name} must be a bounded {'optional ' if allow_empty else ''}string")


def _atom_time(value: datetime | None, name: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class AtomDraft:
    """Explicit single-state candidate; a source quote is a locator, not a truth proof."""

    subject_id: str
    predicate: str
    value: Any
    text: str
    source_quote: str
    scope_level: ScopeLevel = ScopeLevel.SESSION
    kind: str = "fact"
    modality: str = "asserted"
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    change_kind: str = "replace"
    corrects_id: str | None = None
    conditions: tuple[str, ...] = ()
    exceptions: tuple[str, ...] = ()
    negated: bool = False
    field_evidence: tuple[FieldEvidence, ...] = ()

    def __post_init__(self) -> None:
        normalize_qualifiers(self)
        _atom_string(self.subject_id, "subject_id", 256)
        _atom_string(self.predicate, "predicate", 128)
        _atom_string(self.text, "text", 16_384)
        _atom_string(self.source_quote, "source_quote", 16_384, allow_empty=True)
        _atom_string(self.kind, "kind", 64)
        _atom_string(self.modality, "modality", 64)
        if self.value is not None and type(self.value) not in (str, int, float, bool):
            raise ValueError("value must be a JSON scalar for single-state admission")
        if isinstance(self.value, str) and len(self.value) > 16_384:
            raise ValueError("value exceeds the single-state string limit")
        if type(self.value) is int and self.value.bit_length() > 4096:
            raise ValueError("value exceeds the single-state integer limit")
        if type(self.value) is float and not (-float("inf") < self.value < float("inf")):
            raise ValueError("value must be finite")
        try:
            object.__setattr__(self, "scope_level", ScopeLevel(self.scope_level))
        except (TypeError, ValueError) as error:
            raise ValueError("scope_level must be a supported scope") from error
        for name in ("valid_from", "valid_to"):
            object.__setattr__(self, name, _atom_time(getattr(self, name), name))
        if self.valid_from is not None and self.valid_to is not None:
            if self.valid_to <= self.valid_from:
                raise ValueError("valid_to must be after valid_from")
        if self.change_kind not in {"replace", "temporary_override", "correct"}:
            raise ValueError("change_kind must be replace, temporary_override or correct")
        if self.corrects_id is not None:
            _atom_string(self.corrects_id, "corrects_id", 128)
        if (self.change_kind == "correct") != (self.corrects_id is not None):
            raise ValueError("correct requires corrects_id, reserved for corrections")
        if self.change_kind == "temporary_override" and self.valid_to is None:
            raise ValueError("temporary_override requires valid_to")


@dataclass(frozen=True, slots=True)
class SourceAuthority:
    """Host-supplied authority; never derive this envelope from event metadata."""

    source_id: str
    kind: str = "self_report"
    subjects: tuple[str, ...] = ()
    predicates: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _atom_string(self.source_id, "source_id", 256)
        _atom_string(self.kind, "kind", 64)
        for name, limit in (("subjects", 256), ("predicates", 128)):
            values = getattr(self, name)
            if not isinstance(values, (tuple, list)) or len(values) > 256:
                raise ValueError(f"{name} must be a bounded sequence")
            for value in values:
                _atom_string(value, name, limit)
            object.__setattr__(self, name, tuple(sorted(set(values))))


@dataclass(frozen=True, slots=True)
class PredicateSpec:
    predicate: str
    value_type: str = "string"
    allow_self_report: bool = True
    required_evidence_fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _atom_string(self.predicate, "predicate", 128)
        if (
            not isinstance(self.required_evidence_fields, (tuple, list))
            or len(self.required_evidence_fields) > len(EVIDENCE_FIELDS)
            or any(f not in EVIDENCE_FIELDS for f in self.required_evidence_fields)
        ):
            raise ValueError("invalid required evidence fields")
        object.__setattr__(
            self, "required_evidence_fields", tuple(sorted(set(self.required_evidence_fields)))
        )
        _atom_string(self.value_type, "value_type", 64)
        if type(self.allow_self_report) is not bool:
            raise ValueError("allow_self_report must be a boolean")


@dataclass(frozen=True, slots=True)
class AtomDecision:
    candidate_id: str
    action: str
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AdmissionReceipt:
    event_id: str
    candidate_ids: tuple[str, ...]
    claim_ids: tuple[str, ...]
    decisions: tuple[AtomDecision, ...]
    pending_ids: tuple[str, ...] = ()
    duplicate: bool = False


@dataclass(frozen=True, slots=True)
class ExtractedAtom:
    """Untrusted candidate with a locator into the full captured source."""

    draft: AtomDraft
    source_start: int | None = None
    source_end: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.draft, AtomDraft):
            raise ValueError("draft must be an AtomDraft")
        if (self.source_start is None) != (self.source_end is None):
            raise ValueError("source offsets must be provided together")
        if self.source_start is not None and (
            type(self.source_start) is not int or type(self.source_end) is not int
            or self.source_start < 0 or self.source_end <= self.source_start
        ):
            raise ValueError("source offsets must describe a nonempty span")


@dataclass(frozen=True, slots=True)
class AtomReview:
    """Source faithfulness and reuse judgment, separate from domain truth/authority."""

    candidate_index: int
    faithfulness: str
    retention: str
    reasons: tuple[str, ...]

    def __post_init__(self) -> None:
        if type(self.candidate_index) is not int or not 0 <= self.candidate_index < 64:
            raise ValueError("candidate_index must be between 0 and 63")
        if self.faithfulness not in {"supported", "unsupported", "uncertain"}:
            raise ValueError("unsupported faithfulness verdict")
        if self.retention not in {"durable", "session", "transient", "uncertain"}:
            raise ValueError("unsupported retention verdict")
        if not isinstance(self.reasons, (tuple, list)) or not 1 <= len(self.reasons) <= 16:
            raise ValueError("review requires between 1 and 16 reasons")
        for reason in self.reasons:
            _atom_string(reason, "review reason", 128)
        object.__setattr__(self, "reasons", tuple(self.reasons))


@dataclass(frozen=True, slots=True)
class AtomExtractionDecision:
    candidate_index: int
    candidate_id: str | None
    action: str
    reasons: tuple[str, ...]
    faithfulness: str = "uncertain"
    retention: str = "uncertain"
    source_start: int | None = None
    source_end: int | None = None


@dataclass(frozen=True, slots=True)
class AtomExtractionReceipt:
    admission: AdmissionReceipt
    decisions: tuple[AtomExtractionDecision, ...]
    processing_state: str
    failure_codes: tuple[str, ...]
    generator_version: str
    reviewer_version: str
    generation_calls: int
    review_calls: int
    elapsed_ms: float
    # Historical diagnostic only; live reuse requires the pipeline host fence.
    source_audit: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class EvidenceSupport:
    """Time-bounded support/refutation; source attribution is not universal truth."""

    source_event_id: str
    authority_kind: str
    relation: str = "supports"
    support_kind: str = "point"
    support_at: datetime | None = None
    support_from: datetime | None = None
    support_to: datetime | None = None
    recorded_at: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        _atom_string(self.source_event_id, "source_event_id", 256)
        _atom_string(self.authority_kind, "authority_kind", 64)
        if self.relation not in {"supports", "refutes"}:
            raise ValueError("relation must be supports or refutes")
        for name in ("support_at", "support_from", "support_to", "recorded_at"):
            object.__setattr__(self, name, _atom_time(getattr(self, name), name))
        if self.recorded_at is None:
            raise ValueError("recorded_at is required")
        if self.support_kind == "point":
            if (
                self.support_at is None
                or self.support_from is not None
                or self.support_to is not None
            ):
                raise ValueError("point evidence requires only support_at")
        elif self.support_kind == "interval":
            if self.support_from is None or self.support_at is not None:
                raise ValueError("interval evidence requires support_from and no support_at")
            if self.support_to is not None and self.support_to <= self.support_from:
                raise ValueError("support_to must be after support_from")
        else:
            raise ValueError("support_kind must be point or interval")
