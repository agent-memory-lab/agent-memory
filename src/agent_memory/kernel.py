from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from inspect import isawaitable
from json import dumps
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from .consolidation.admission import AdmissionPolicy
from .consolidation.admission_runtime import ATOM_EVENT_TYPES, ATOM_PREFIX, AdmissionEngine
from .consolidation.atom_extraction import AtomExtractionPipeline, extraction_receipt
from .domain import (
    PROTOCOL_VERSION,
    SCHEMA_VERSION,
    AdmissionReceipt,
    AtomDraft,
    AtomExtractionReceipt,
    Claim,
    ClaimDraft,
    ClaimProposalOperation,
    ClaimStatus,
    DecisionRecord,
    Episode,
    EvaluationRecord,
    FeedbackPage,
    FeedbackReceipt,
    FeedbackStatus,
    ForgetMode,
    ForgetRequest,
    ForgetResult,
    IngestResult,
    MemoryBlock,
    MemoryBundle,
    MemoryCapabilities,
    MemoryChannel,
    MemoryEvent,
    MemoryItem,
    MemoryKind,
    MemoryProposal,
    MemoryQuery,
    MemoryScope,
    MemoryUsage,
    OutcomeEvent,
    Procedure,
    ProposalResult,
    ProposalStatus,
    Provenance,
    ProviderManifest,
    RetrievalTrace,
    RewardSignal,
    ScopeLevel,
    SourceAuthority,
    StateDelta,
    canonical_json,
    utc_now,
)
from .event_identity import check_event_payload
from .extraction_result import (
    ExtractionDiagnostic,
    ExtractionError,
    ExtractionFormatError,
    ExtractionProviderError,
    ExtractionRejection,
    ExtractionReport,
)
from .lifecycle import is_memory_context
from .operations.consolidation_outbox import (
    drain_consolidation_cancellations,
    drain_consolidation_outbox,
)
from .operations.restore_readiness import (
    RestoreReadiness,
    native_restore_access,
    serving_access,
    serving_write,
)
from .ports import (
    BitemporalMemoryRepository,
    ClaimExtractor,
    ClaimWriter,
    ConsolidationScheduler,
    MemoryPolicy,
    MemoryRepository,
    MemoryUnitOfWork,
    ProposalTransaction,
    Reranker,
    supports_claim_history,
    supports_delivery_guard,
    supports_source_context,
)
from .retrieval.config import NativeRetrievalOptions
from .retrieval.fact_lookup import (
    FACT_EVENT,
    FactGroup,
    is_fact_event,
    registered_event_fields,
    registered_questions,
)
from .retrieval.lossless_packing import LosslessBudget
from .retrieval.packing import pack_native_evidence, token_estimate as _token_estimate
from .retrieval.packing_policy import PACKING_VERSIONS
from .retrieval.temporal_history import claim_as_known, temporal_candidates
from .retrieval.trace import persist_trace, request_bundle_id

if TYPE_CHECKING:
    from .extensions.protocol import ConsolidationResult


def _canonical_value(value: Any) -> str:
    return dumps(value, sort_keys=True, separators=(",", ":"), default=str)


class MemoryKernel:
    MAX_PENDING_FEEDBACK_PER_SCOPE = 1_000

    def __init__(
        self,
        repository: MemoryRepository,
        extractor: ClaimExtractor,
        policy: MemoryPolicy,
        reranker: Reranker,
        *,
        provider_name: str = "sqlite-local",
        provider_version: str = "0.1.0",
        capabilities: MemoryCapabilities | None = None,
        consolidation_scheduler: ConsolidationScheduler | None = None,
        trusted_evaluator_ids: Collection[str] | None = None,
        packing_version: str = "v2",
        passage_reranker: Reranker | None = None,
        enable_source_context: bool = True,
        lossless_packing_budget: LosslessBudget | None = None,
        fact_questions: Mapping[str, FactGroup] | None = None,
        restore_readiness: RestoreReadiness | None = None,
        require_delivery_guard: bool = False,
        fact_event_fields: Mapping[tuple[str, str], str] | None = None,
    ) -> None:
        self._retrieval_options = NativeRetrievalOptions(
            packing_version, passage_reranker, enable_source_context,
            lossless_packing_budget, require_delivery_guard,
        )
        self.restore_readiness = restore_readiness
        self._fact_questions = registered_questions(fact_questions)
        self._fact_event_fields = registered_event_fields(fact_event_fields, self._fact_questions)
        if self._fact_questions and not all(
            callable(getattr(repository, method, None))
            for method in ("read_fact_group", "save_fact_lookup_trace")
        ):
            raise ValueError("registered fact questions require a native fact group reader")
        has_delivery_guard = supports_delivery_guard(repository)
        if require_delivery_guard and not has_delivery_guard:
            raise ValueError("repository lacks required final delivery guard")
        self._repository = repository
        self._extractor = extractor
        self._policy = policy
        self._reranker = reranker
        self._consolidation_scheduler = consolidation_scheduler
        self._trusted_evaluator_ids = (
            frozenset(trusted_evaluator_ids) if trusted_evaluator_ids is not None else None
        )
        self._manifest = ProviderManifest(
            name=provider_name,
            version=provider_version,
            protocol_version=PROTOCOL_VERSION,
            schema_version=SCHEMA_VERSION,
            capabilities=replace(
                capabilities or MemoryCapabilities(),
                bitemporal_claims=supports_claim_history(repository),
                final_delivery_guard=has_delivery_guard,
                source_context=supports_source_context(repository),
                packing_versions=PACKING_VERSIONS,
                lossless_packing=True,
            ),
        )

    def _native_restore_access(self):
        return native_restore_access(self._repository, self.restore_readiness)

    def serving_access(self, scope):
        return serving_access(self._repository, self.restore_readiness, scope)

    @property
    def retrieval_options(self) -> NativeRetrievalOptions:
        return self._retrieval_options

    def forwarding_read(self, scope):
        return serving_access(self._repository, self.restore_readiness, scope, forwarding=True)

    async def initialize(self) -> None:
        await self._repository.initialize()
        async with self._native_restore_access():
            if self.restore_readiness is not None:
                await self.restore_readiness.verify(self._repository)
        if self._consolidation_scheduler is not None:
            self._require_consolidation_outbox()
            await self.retry_consolidation(limit=64)

    async def close(self) -> None:
        close = getattr(self._repository, "close", None)
        if callable(close):
            result = close()
            if isawaitable(result):
                await result

    def _require_consolidation_outbox(self) -> None:
        methods = (
            "claim_consolidation_intent",
            "consolidation_delivery_is_current",
            "consolidation_source_is_live",
            "complete_consolidation_intent",
            "fail_consolidation_intent",
            "consolidation_intent_state",
            "pending_consolidation_cancellations",
            "ack_consolidation_cancellation",
            "fail_consolidation_cancellation",
            "request_consolidation_cancellation",
        )
        if not all(callable(getattr(self._repository, name, None)) for name in methods):
            raise NotImplementedError("repository lacks transactional consolidation outbox")

    async def retry_consolidation(
        self,
        *,
        scope: MemoryScope | None = None,
        limit: int = 64,
        lease_seconds: int = 60,
    ) -> dict[str, int]:
        """Retry committed scheduling intents; the scheduler deduplicates event identity."""
        async with self.serving_access(scope):
            if self._consolidation_scheduler is None:
                raise RuntimeError("no consolidation scheduler is configured")
            self._require_consolidation_outbox()
            cancellations = await drain_consolidation_cancellations(
                self._repository,
                self._consolidation_scheduler,
                scope=scope,
                limit=limit,
            )
            deliveries = await drain_consolidation_outbox(
                self._repository,
                self._consolidation_scheduler,
                scope=scope,
                limit=limit,
                lease_seconds=lease_seconds,
                before_dispatch=self._check_restore_dispatch,
            )
            return {
                **deliveries,
                **{f"cancellation_{key}": value for key, value in cancellations.items()},
            }

    async def _check_restore_dispatch(self, scope):
        async with self._native_restore_access():
            if self.restore_readiness is not None:
                await self.restore_readiness.verify(self._repository, scope)

    async def _save_consolidation_intent(
        self,
        uow: MemoryUnitOfWork,
        event: MemoryEvent,
        result: IngestResult,
    ) -> None:
        if self._consolidation_scheduler is None or is_memory_context(event):
            return
        writer = getattr(uow, "save_consolidation_intent", None)
        if not callable(writer):
            raise NotImplementedError("unit of work lacks transactional consolidation outbox")
        await writer(event, result)

    async def _finish_ingestion(self, event: MemoryEvent, result: IngestResult) -> IngestResult:
        if self._consolidation_scheduler is None or is_memory_context(event):
            return result
        await drain_consolidation_outbox(
            self._repository,
            self._consolidation_scheduler,
            scope=event.scope,
            event_id=event.id,
            limit=1,
            before_dispatch=self._check_restore_dispatch,
        )
        state = await self._repository.consolidation_intent_state(event.scope, event.id)
        status = (
            "cancelled"
            if state in (None, "cancelled")
            else "delivered"
            if state == "delivered"
            else "pending"
        )
        if status == "cancelled":
            await drain_consolidation_cancellations(
                self._repository,
                self._consolidation_scheduler,
                scope=event.scope,
                limit=64,
            )
        return replace(result, consolidation_status=status)

    async def _extract_with_diagnostic(self, event: MemoryEvent) -> ExtractionReport:
        method = getattr(self._extractor, "extract_with_report", None)
        try:
            extracted = (
                await method(event) if callable(method) else await self._extractor.extract(event)
            )
        except ExtractionError:
            raise
        except Exception as error:
            raise ExtractionProviderError(
                ExtractionDiagnostic("error", error_type=type(error).__name__)
            ) from error
        if callable(method):
            report = extracted
            if not isinstance(report, ExtractionReport):
                raise ExtractionFormatError(
                    ExtractionDiagnostic(
                        "error",
                        error_type="invalid_extractor_report",
                    )
                )
            return report
        drafts = extracted
        if (
            not isinstance(drafts, Sequence)
            or isinstance(drafts, (str, bytes))
            or any(not isinstance(draft, ClaimDraft) for draft in drafts)
        ):
            raise ExtractionFormatError(
                ExtractionDiagnostic(
                    "error",
                    error_type="invalid_extractor_output",
                )
            )
        values = tuple(drafts)
        return ExtractionReport(
            values,
            ExtractionDiagnostic(
                "completed" if values else "empty",
                len(values),
                len(values),
            ),
        )

    async def ingest_fact(
        self, scope: MemoryScope, question: str, value: str, *, valid_from: datetime,
        corrects_id: str | None, idempotency_key: str, actor: str, max_metadata_bytes: int,
    ) -> IngestResult:
        """Use the host's registered field and publish its source and value atomically."""
        if any(type(v) is not str or not v.strip() for v in (question, actor, idempotency_key)):
            raise ValueError("question, actor and idempotency_key must be nonempty text")
        group = self._fact_questions.get(question.strip())
        if not group or not group.claim_key or group.value_template is not None:
            raise ValueError("registered plain fact required")
        if scope.project(group.scope_level) != scope:
            raise ValueError("fact write cannot broaden scope")
        if not isinstance(valid_from, datetime) or valid_from.utcoffset() is None:
            raise ValueError("valid_from must include a timezone")
        start = valid_from.astimezone(UTC)
        metadata = {
            "claim_key": group.claim_key, "valid_from": start.isoformat(), "corrects_id": corrects_id,
        }
        if len(dumps(metadata, ensure_ascii=False, default=str).encode()) > max_metadata_bytes:
            raise ValueError("event metadata exceeds max_metadata_bytes")
        now = utc_now()
        event = MemoryEvent(
            scope, group.correction_event_type(scope) if corrects_id else FACT_EVENT, value,
            metadata=metadata, actor=actor, occurred_at=now, ingested_at=now,
            idempotency_key=idempotency_key,
        )
        draft = ClaimDraft(
            group.claim_key, value, value, scope_level=group.scope_level,
            valid_from=start, corrects_id=corrects_id,
            provenance=Provenance(
                (event.id,), "registered_fact", self._manifest.name, created_at=now,
            ),
        )
        async with self.serving_access(scope):
            if not await self._policy.should_extract(event) or not await self._policy.accept_claim(
                event, draft,
            ):
                raise PermissionError("registered fact rejected by policy")
            return await self._ingest_event(event, fact=draft)

    async def ingest_event(self, event: MemoryEvent) -> IngestResult:
        if is_fact_event(event.event_type):
            raise ValueError("registered facts require remember_fact")
        async with self.serving_access(event.scope):
            return await self._ingest_event(event)

    async def _ingest_event(
        self, event: MemoryEvent, *, fact: ClaimDraft | None = None,
    ) -> IngestResult:
        if event.event_type in ATOM_EVENT_TYPES:
            raise ValueError("typed atom events require admit_event or resolve_atom")
        duplicate_result = None
        stored_event = None
        # Registered writes have no model work. Check their key once in the write UoW.
        if event.idempotency_key and fact is None:
            async with serving_write(self._repository) as uow:
                stored = await uow.find_event_by_idempotency(event.scope, event.idempotency_key)
                if stored:
                    self._check_event_duplicate(stored, event)
                    claim_ids = tuple(await uow.claim_ids_for_event(stored.id))
                    duplicate_result = IngestResult(stored.id, claim_ids, (), True, ())
                    stored_event = stored
                    await self._save_consolidation_intent(uow, stored, duplicate_result)
            if duplicate_result is not None:
                return await self._finish_ingestion(stored_event, duplicate_result)

        drafts: Sequence[ClaimDraft] = ()
        diagnostic = ExtractionDiagnostic("skipped")
        if fact is not None:
            drafts = (fact,)
        elif not is_memory_context(event) and await self._policy.should_extract(event):
            await self._check_restore_dispatch(event.scope)
            report = await self._extract_with_diagnostic(event)
            accepted: list[ClaimDraft] = []
            seen_drafts: set[tuple[ScopeLevel, str]] = set()
            rejected = list(report.diagnostic.rejections)
            for draft in report.drafts:
                dedup_key = (draft.scope_level, draft.key)
                if dedup_key in seen_drafts:
                    rejected.append(ExtractionRejection(None, "duplicate_claim_key"))
                    continue
                if await self._policy.accept_claim(event, draft):
                    seen_drafts.add(dedup_key)
                    accepted.append(draft)
                else:
                    rejected.append(ExtractionRejection(None, "memory_policy_rejected"))
            drafts = tuple(accepted)
            status = report.diagnostic.status
            if report.diagnostic.successful:
                status = "completed" if drafts else ("rejected" if rejected else "empty")
            diagnostic = replace(
                report.diagnostic,
                status=status,
                accepted_count=len(drafts),
                rejections=tuple(rejected),
            )

        async with serving_write(self._repository) as uow:
            if event.idempotency_key:
                stored = await uow.find_event_by_idempotency(event.scope, event.idempotency_key)
                if stored:
                    self._check_event_duplicate(stored, event)
                    claim_ids = tuple(await uow.claim_ids_for_event(stored.id))
                    if fact is not None and len(claim_ids) != 1:
                        raise ValueError("registered fact no longer available")
                    duplicate_result = IngestResult(stored.id, claim_ids, (), True, ())
                    stored_event = stored
                    await self._save_consolidation_intent(uow, stored, duplicate_result)
            if duplicate_result is None:
                await uow.append_event(event)
                accepted_ids: list[str] = []
                delta_ids: list[str] = []
                superseded_ids: list[str] = []
                for draft in drafts:
                    claim, delta, superseded = await self._apply_claim(uow, event, draft)
                    accepted_ids.append(claim.id)
                    if delta:
                        await uow.save_state_delta(delta)
                        delta_ids.append(delta.id)
                    if superseded:
                        superseded_ids.append(superseded)
                result = IngestResult(
                    event_id=event.id,
                    claim_ids=tuple(accepted_ids),
                    state_delta_ids=tuple(delta_ids),
                    duplicate=False,
                    superseded_claim_ids=tuple(superseded_ids),
                    extraction=diagnostic,
                )
                await self._save_consolidation_intent(uow, event, result)
        if duplicate_result is not None:
            return await self._finish_ingestion(stored_event, duplicate_result)
        return await self._finish_ingestion(event, result)

    @staticmethod
    def _check_event_duplicate(stored: MemoryEvent, incoming: MemoryEvent) -> None:
        registered = is_fact_event(stored.event_type) or is_fact_event(incoming.event_type)
        if registered:
            if (stored.event_type != incoming.event_type or stored.actor != incoming.actor
                    or stored.content != incoming.content or stored.metadata != incoming.metadata):
                raise ValueError("registered fact idempotency conflict")
        stored_lifecycle = stored.metadata.get("lifecycle")
        incoming_lifecycle = incoming.metadata.get("lifecycle")
        stored_hash = (
            stored_lifecycle.get("content_hash") if isinstance(stored_lifecycle, Mapping) else None
        )
        incoming_hash = (
            incoming_lifecycle.get("content_hash")
            if isinstance(incoming_lifecycle, Mapping)
            else None
        )
        if (stored_hash is not None or incoming_hash is not None) and stored_hash != incoming_hash:
            raise ValueError("lifecycle event ID reused with different content")
        if not registered:
            check_event_payload(stored, incoming)

    async def _apply_claim(
        self,
        uow: ClaimWriter,
        event: MemoryEvent,
        draft: ClaimDraft,
    ) -> tuple[Claim, StateDelta | None, str | None]:
        if draft.key.startswith(ATOM_PREFIX):
            raise ValueError("atom keys are reserved for typed admission")
        claim_scope = event.scope.project(draft.scope_level)
        previous = await uow.find_current_claim(claim_scope, draft.key)
        corroborates = bool(
            previous
            and _canonical_value(previous.value) == _canonical_value(draft.value)
            and draft.corrects_id is None
            and draft.valid_to is None
            and draft.valid_from is None
            and previous.valid_to is None
            and previous.valid_from <= event.occurred_at
        )
        effective_check = getattr(uow, "claim_is_effective", None)
        if corroborates and callable(effective_check):
            corroborates = await effective_check(previous, event.occurred_at)
        if corroborates:
            await uow.add_claim_source(previous.id, event.id)
            return previous, None, None

        now = utc_now()
        claim_id = str(
            uuid5(NAMESPACE_URL, f"{event.id}:{claim_scope.partition_key()}:{draft.key}")
        )
        provenance = draft.provenance or Provenance(
            source_event_ids=(event.id,),
            extractor=type(self._extractor).__name__,
            provider=self._manifest.name,
            source_uri=event.source_uri,
        )
        claim = Claim(
            id=claim_id,
            scope=claim_scope,
            key=draft.key,
            value=draft.value,
            text=draft.text,
            confidence=draft.confidence,
            importance=draft.importance,
            status=ClaimStatus.ACTIVE,
            provenance=provenance,
            valid_from=draft.valid_from or event.occurred_at,
            created_at=now,
            valid_to=draft.valid_to,
            corrects_id=draft.corrects_id,
            version=(previous.version + 1) if previous else 1,
            supersedes=previous.id if previous else None,
        )
        operation = "replace" if previous else "add"
        if previous:
            await uow.replace_current_claim(previous, claim)
        else:
            await uow.save_claim(claim)

        delta = StateDelta(
            id=str(uuid5(NAMESPACE_URL, f"delta:{claim.id}")),
            scope=claim_scope,
            key=claim.key,
            operation=operation,
            source_event_id=event.id,
            current_claim_id=claim.id,
            previous_claim_id=previous.id if previous else None,
            created_at=now,
        )
        return claim, delta, previous.id if previous else None

    async def get_state(self, scope: MemoryScope) -> tuple[Claim, ...]:
        async with self.serving_access(scope):
            return await self._get_state(scope)

    async def _get_state(self, scope: MemoryScope) -> tuple[Claim, ...]:
        now = utc_now()
        atoms, _ = await AdmissionEngine(self._repository).state(scope, valid_at=now, known_at=now)
        legacy = await self._repository.current_claims(scope)
        return (await self._legacy_state(scope, legacy)) + atoms

    async def get_state_bounded(self, scope: MemoryScope, *, limit: int) -> tuple[Claim, ...]:
        async with self.serving_access(scope):
            return await self._get_state_bounded(scope, limit=limit)

    async def _get_state_bounded(self, scope: MemoryScope, *, limit: int) -> tuple[Claim, ...]:
        """Bound output only after complete atom conflicts and legacy visibility checks.

        Stores may bound legacy hydration, but atom projection and protected-source
        closure remain complete. Older repositories retain the exact full-read path.
        """
        if type(limit) is not int or limit < 1:
            raise ValueError("state limit must be a positive integer")
        reader = getattr(self._repository, "bounded_legacy_claims", None)
        if not callable(reader):
            return (await self.get_state(scope))[:limit]
        now = utc_now()
        atoms, _ = await AdmissionEngine(self._repository).state(scope, valid_at=now, known_at=now)
        legacy = tuple(await reader(scope, limit=limit, valid_at=now, known_at=now))
        return (legacy + atoms)[:limit]

    async def extract_event(
        self, event: MemoryEvent, *, pipeline: AtomExtractionPipeline,
        authority: SourceAuthority, policy: AdmissionPolicy,
    ) -> AtomExtractionReceipt:
        async with self.serving_access(event.scope):
            return await pipeline.process(
                self._repository, event, authority=authority, policy=policy,
                before_dispatch=self._check_restore_dispatch,
            )

    async def extraction_status(
        self, scope: MemoryScope, idempotency_key: str,
    ) -> AtomExtractionReceipt | None:
        async with self.serving_access(scope):
            engine = AdmissionEngine(self._repository)
            stored = await engine.extraction_status(scope, idempotency_key)
            return extraction_receipt(*stored) if stored is not None else None

    async def admit_event(
        self, event: MemoryEvent, drafts: Sequence[AtomDraft], *,
        authority: SourceAuthority, policy: AdmissionPolicy,
    ) -> AdmissionReceipt:
        async with self.serving_access(event.scope):
            return await AdmissionEngine(self._repository).admit(
                event, drafts, authority=authority, policy=policy,
            )

    async def retract_atom(self, scope: MemoryScope, candidate_id: str, **termination: Any):
        async with self.serving_access(scope):
            return await AdmissionEngine(self._repository).retract(scope, candidate_id, **termination)

    async def resolve_atom(
        self, scope: MemoryScope, candidate_id: str, **review: Any,
    ) -> AdmissionReceipt:
        async with self.serving_access(scope):
            return await AdmissionEngine(self._repository).resolve(scope, candidate_id, **review)

    async def admission_status(
        self, scope: MemoryScope, candidate_id: str,
    ) -> dict[str, Any] | None:
        AdmissionEngine(self._repository)._require_support()
        async with self.serving_access(scope):
            return await self._repository.admission_record(scope, candidate_id)

    async def admission_history(
        self, scope: MemoryScope, candidate_id: str,
    ) -> tuple[dict[str, Any], ...]:
        AdmissionEngine(self._repository)._require_support()
        async with self.serving_access(scope):
            return await self._repository.admission_record_versions(scope, candidate_id)

    async def _protected_atom_sources(self, scope: MemoryScope) -> set[str]:
        reader = getattr(self._repository, "admission_protected_sources", None)
        return set(await reader(scope)) if callable(reader) else set()

    async def _legacy_state(self, scope: MemoryScope, claims: Sequence[Claim]) -> tuple[Claim, ...]:
        protected = await self._protected_atom_sources(scope)
        return tuple(c for c in claims if not c.key.startswith(ATOM_PREFIX)
                     and not c.id.startswith("atom-claim:")
                     and not protected.intersection(c.provenance.source_event_ids))

    async def _guard_atom_candidates(
        self, scope: MemoryScope, candidates: Sequence[MemoryItem],
    ) -> tuple[MemoryItem, ...]:
        reader = getattr(self._repository, "admission_records", None)
        rows = await reader(scope) if callable(reader) else ()
        sources = await self._protected_atom_sources(scope)
        claim_ids = {row["payload"].get("claim_id") for row in rows}
        return tuple(item for item in candidates
                     if item.id not in sources and item.id not in claim_ids
                     and not item.id.startswith("atom-claim:")
                     and not str(item.metadata.get("key", "")).startswith(ATOM_PREFIX)
                     and item.metadata.get("event_type") not in ATOM_EVENT_TYPES
                     and not sources.intersection(item.metadata.get("source_event_ids", ())))

    async def guard_admission_bundle(
        self, scope: MemoryScope, bundle: MemoryBundle,
    ) -> MemoryBundle:
        """Apply native admission to custom retrieval pipeline results as a final gate."""
        async with self.serving_access(scope):
            return await self._guard_admission_bundle(scope, bundle)

    async def _guard_admission_bundle(self, scope, bundle):
        now = utc_now()
        atoms, info = await AdmissionEngine(self._repository).state(
            scope, valid_at=now, known_at=now,
        )
        atom_by_id = {c.id: c for c in atoms}
        legacy = await self._legacy_state(scope, bundle.current_state)
        current = legacy + tuple(atom_by_id[c.id] for c in bundle.current_state
                                 if c.id in atom_by_id)
        memories = await self._guard_atom_candidates(scope, bundle.relevant_memories)
        episodes = await self._guard_atom_candidates(scope, bundle.episodes)
        procedures = await self._guard_atom_candidates(scope, bundle.procedures)
        ids = {c.id for c in [*current, *memories, *episodes, *procedures]}
        from .retrieval.delivery_guard import refresh_packing_evidence

        metadata = dict(bundle.retrieval_metadata)
        refresh_packing_evidence(metadata, current, (*memories, *episodes, *procedures))
        return replace(bundle, current_state=current, relevant_memories=memories,
                       episodes=episodes, procedures=procedures,
                       citations=tuple(c for c in bundle.citations if c.memory_id in ids),
                       retrieval_metadata={**metadata, **info,
                                           "atom_support": {key: value for key, value in
                                                            info["atom_support"].items()
                                                            if key in ids}},
                       token_estimate=sum(_token_estimate(c.text)
                                          for c in [*current, *memories, *episodes, *procedures]))

    def _claim_history(self) -> BitemporalMemoryRepository:
        if not supports_claim_history(self._repository):
            raise NotImplementedError("provider does not support bitemporal claims")
        return self._repository

    async def get_state_at(
        self, scope: MemoryScope, *, valid_at: datetime, known_at: datetime
    ) -> tuple[Claim, ...]:
        # Capability checks are pure. Unsupported operations must fail before
        # the native serving fence opens (and may create) a SQLite file.
        history = self._claim_history()
        async with self.serving_access(scope):
            atoms, _ = await AdmissionEngine(self._repository).state(
                scope, valid_at=valid_at, known_at=known_at,
            )
            legacy = await history.claims_at(scope, valid_at=valid_at, known_at=known_at)
            return (await self._legacy_state(scope, legacy)) + atoms

    async def guard_native_delivery(self, query: MemoryQuery, bundle: MemoryBundle) -> MemoryBundle:
        """Recheck every event against this store, without external resolver delegation."""
        async with self.serving_access(query.scope):
            return await self._finalize_retrieval(query, bundle)

    async def guard_pipeline_delivery(
        self, query: MemoryQuery, bundle: MemoryBundle,
    ) -> MemoryBundle:
        async with self.serving_access(query.scope):
            return await self._guard_pipeline_delivery(query, bundle)

    async def _guard_pipeline_delivery(
        self, query: MemoryQuery, bundle: MemoryBundle,
    ) -> MemoryBundle:
        """Use the same final authority and budget boundary as native retrieval."""
        from .retrieval.pipeline_delivery import normalize_pipeline_bundle

        return await self._finalize_retrieval(
            query, normalize_pipeline_bundle(bundle), pipeline=True,
        )

    async def _finalize_retrieval(
        self,
        query: MemoryQuery,
        bundle: MemoryBundle,
        *,
        pipeline: bool = False,
        reader_budget=None,
    ) -> MemoryBundle:
        if supports_delivery_guard(self._repository):
            if pipeline:
                bundle = await self._repository.guard_retrieval_delivery(
                    query, bundle, pipeline=True,
                )
            else:
                bundle = await self._repository.guard_retrieval_delivery(query, bundle)
        else:
            if self.retrieval_options.require_delivery_guard:
                raise RuntimeError("required final delivery guard is unavailable")
            if pipeline:
                bundle = await self.guard_admission_bundle(query.scope, bundle)
            details = {"status": "unsupported"}
            if pipeline:
                details["external_content_authority"] = "configured_pipeline_resolver"
            bundle = replace(bundle, retrieval_metadata={
                **bundle.retrieval_metadata, "delivery_guard": details,
            })
        if self.retrieval_options.require_delivery_guard:
            from .retrieval.delivery_guard import require_validated_delivery
            require_validated_delivery(bundle)
        # No I/O after final authorization. Count only the final immutable evidence.
        budget = reader_budget or self.retrieval_options.lossless_packing_budget
        if budget is not None:
            return budget.finalize_bundle(bundle, query.token_budget)
        return bundle

    def handles_fact_question(self, text: str) -> bool:
        return text.strip() in self._fact_questions

    async def retrieve(self, query: MemoryQuery) -> MemoryBundle:
        return await self._guarded_retrieve(query)

    async def retrieve_event_candidates(self, query: MemoryQuery) -> MemoryBundle:
        """Try bounded question anchors on an empty primary event search."""
        return await self._guarded_retrieve(query, event_fallback=True)

    async def _guarded_retrieve(self, query, **options):
        # Registered fact questions use the fact store's own temporal route.
        historical = query.valid_at is not None or query.known_at is not None
        history = None
        if historical and not self.handles_fact_question(query.text):
            history = self._claim_history()
        async with self.serving_access(query.scope):
            return await self._retrieve(query, history=history, **options)

    async def retrieve_for_contract(
        self, contract, *, reader_budget: LosslessBudget
    ) -> MemoryBundle:
        from .retrieval.question_packing import QuestionPacking

        plan = QuestionPacking.for_contract(contract)
        if not isinstance(reader_budget, LosslessBudget):
            raise ValueError("question packing requires a complete reader-input counter")
        if self.retrieval_options.lossless_packing_budget is not None:
            raise ValueError(
                "question packing and configured lossless packing are separate policies"
            )
        return await self._guarded_retrieve(
            contract.query, plan=plan, reader_budget=reader_budget,
            contract_id=contract.fingerprint if contract.query.trace_enabled else None,
        )

    async def _rank_and_pack(self, query, current, candidates, plan, reader_budget, historical, requirements):
        """Rank, expand and select one bounded pool before final authorization."""
        await self._check_restore_dispatch(query.scope)
        ranked = await self._reranker.rerank(query, candidates)

        from .retrieval.candidate_selection import stage_summary
        from .retrieval.source_context import (
            CONTEXT_POLICY,
            MAX_CONTEXT_CANDIDATES,
            context_anchors,
        )

        # Optional small-to-big context reads happen after the fixed embedding
        # batch. Added windows carry inherited relevance, never semantic scores.
        context = ()
        anchors = ()
        context_status = "unsupported"
        if historical:
            context_status = "disabled_historical"
        elif MemoryChannel.SEMANTIC not in query.channels:
            context_status = "disabled_channel"
        elif not self.retrieval_options.enable_source_context:
            context_status = "disabled_config"
        elif supports_source_context(self._repository):
            anchors = context_anchors(query, ranked)
            expanded = await self._repository.expand_source_context(
                query, ranked, MAX_CONTEXT_CANDIDATES,
            )
            context = tuple(expanded)[:MAX_CONTEXT_CANDIDATES]
            context_status = "applied"
        # Existing ranked atoms came from AdmissionEngine's governed temporal
        # path. Applying the legacy-source guard to them again would erase valid
        # atoms; only newly read raw context needs this additional source gate.
        context = await self._guard_atom_candidates(query.scope, context) if context else ()
        packing_input = (*ranked, *context)
        passage_options = {}
        options = self.retrieval_options
        if plan is None and options.passage_reranker is not None:
            from .retrieval.passage_reranking import rerank_passages
            await self._check_restore_dispatch(query.scope)
            passage_options["passages"] = await rerank_passages(
                query, packing_input, options.passage_reranker,
            )
        if plan is not None:
            from .retrieval.question_packing import pack_for_question
            packed = pack_for_question(query, current, packing_input, plan, reader_budget)
        elif options.lossless_packing_budget is None:
            from .retrieval.packing import protect_first_match

            # An inferred gap can justify another search, never a policy change.
            version = options.packing_version

            def select_raw(*, preserve_matches=False):
                return pack_native_evidence(query, current, packing_input, version=version,
                    requirements=requirements, preserve_matches=preserve_matches, **passage_options)

            packed = select_raw()
            if version == "v2" and not current and not historical:
                packed = protect_first_match(packing_input, packed, lambda: select_raw(preserve_matches=True))
        else:
            from .retrieval.lossless_packing import pack_preserving_evidence
            packed = pack_preserving_evidence(
                query, current, packing_input, budget=options.lossless_packing_budget,
            )
        if requirements and "packing_coverage_plan" not in packed.metadata:
            from .retrieval.coverage_plan import coverage_plan

            coverage = coverage_plan(query.text, packing_input, requirements)
            packed = replace(packed, metadata={**packed.metadata,
                "packing_coverage_plan": coverage.metadata((*packed.state, *packed.items))})
        from .retrieval.coverage_plan import question_time_reference

        return packed, {
            **(question_time_reference(query.text) if requirements else {}),
            "source_context_expansion": {
                "policy": CONTEXT_POLICY, "status": context_status,
                "anchor_count": len(anchors), "candidate_count": len(context),
                "semantic_scoring": False,
            },
            "retrieval_stages": {
                "candidate_recall": stage_summary(candidates),
                "reranked": stage_summary(ranked),
                "source_context": stage_summary(context),
                "packing_input": stage_summary(packing_input),
                "packed": stage_summary(packed.items),
            } if query.trace_enabled else {},
        }

    async def _retrieve(
        self, query, *, history, plan=None, reader_budget=None, contract_id=None, event_fallback=False,
    ) -> MemoryBundle:
        group = self._fact_questions.get(query.text.strip())
        bundle_id = (
            request_bundle_id(
                query, group, contract_id, reader_budget.tokenizer if reader_budget else None
            )
            if query.trace_enabled and query.request_id is not None else str(uuid4())
        )
        if group is not None:
            if plan and plan.kind not in ("fact", "temporal"):
                raise ValueError(
                    "registered fact cannot satisfy a collection or comparison contract"
                )
            from .retrieval.fact_delivery import retrieve_fact

            return await retrieve_fact(
                self._repository,
                query,
                group,
                self._manifest.capabilities,
                reader_budget or self.retrieval_options.lossless_packing_budget,
                utc_now,
                bundle_id,
            )
        now = utc_now()
        historical = history is not None
        valid_at, known_at = query.valid_at or now, query.known_at or now
        atoms, atom_info = await AdmissionEngine(self._repository).state(
            query.scope, valid_at=valid_at, known_at=known_at,
        )
        if history is not None:
            # Resolve both axes once so state and candidates use the same snapshot.
            query = replace(query, valid_at=valid_at, known_at=known_at)
            legacy = await history.claims_at(query.scope, valid_at=valid_at, known_at=known_at)
            selected = (await self._legacy_state(query.scope, legacy)) + atoms
            # Rerankers and reader budget callbacks run before final delivery.
            historical_state = tuple(claim_as_known(c, known_at) for c in selected)
        else:
            historical_state = None
        current = ()
        if query.include_current_state:
            current = (
                historical_state
                if historical_state is not None
                else await self._legacy_state(
                    query.scope, await self._repository.current_claims(query.scope),
                ) + atoms
            )
        from .retrieval.evidence_research_contracts import QueryContract
        from .retrieval.question_packing import covered_requirements, search_requirements

        requirements = ()
        atom_candidates = ()
        if historical_state is None:
            requirements = plan.requirements if plan else QueryContract.independent_requirements(query)
            discovered = await self._repository.search(query, query.limit * 6)
            if event_fallback and not discovered and not requirements:
                from .retrieval.question_packing import search_event_anchors
                discovered = await search_event_anchors(self._repository, query)
            candidates = await self._guard_atom_candidates(query.scope, discovered)
            if MemoryChannel.SEMANTIC in query.channels:
                atom_candidates = tuple(temporal_candidates(atoms, query.text, query.limit * 6, skip_unparsed=True))
                candidates += atom_candidates
        else:
            candidates = (
                temporal_candidates(historical_state, query.text, query.limit * 6, skip_unparsed=True)
                if MemoryChannel.SEMANTIC in query.channels else ()
            )
        packed, stages = await self._rank_and_pack(
            query, current, candidates, plan, reader_budget, historical, requirements,
        )
        if requirements:
            covered = covered_requirements(packed)
            missing = [r for r in requirements if r.id not in covered]
            if missing:
                supplemented = await search_requirements(self._repository, query, discovered, missing)
                if supplemented:
                    retry_candidates = await self._guard_atom_candidates(query.scope, supplemented)
                    retry_candidates += atom_candidates
                    retry, retry_stages = await self._rank_and_pack(
                        query, current, retry_candidates, plan, reader_budget, historical, requirements,
                    )
                    if (covered < covered_requirements(retry)
                            and {c.id for c in packed.state} <= {c.id for c in retry.state}):
                        packed, stages, candidates = retry, retry_stages, retry_candidates
        selected_state = packed.state
        selected = packed.items
        citations = packed.citations
        used_tokens = packed.tokens

        episodes = tuple(item for item in selected if item.kind == MemoryKind.EPISODE)
        procedures = tuple(item for item in selected if item.kind == MemoryKind.PROCEDURE)
        relevant = tuple(
            item for item in selected if item.kind not in (MemoryKind.EPISODE, MemoryKind.PROCEDURE)
        )
        bundle = MemoryBundle(
            current_state=tuple(selected_state),
            relevant_memories=relevant,
            episodes=episodes,
            procedures=procedures,
            citations=tuple(citations),
            token_estimate=used_tokens,
            retrieval_metadata={
                "candidate_count": len(candidates),
                "selected_count": len(selected),
                "state_count": len(selected_state),
                **stages,
                **packed.metadata,
                "protocol_version": PROTOCOL_VERSION,
                **atom_info,
                "atom_support": {
                    key: value for key, value in atom_info["atom_support"].items()
                    if key in {c.id for c in [*selected_state, *selected]}
                },
                **(
                    {
                        "valid_at": query.valid_at.isoformat(),
                        "known_at": query.known_at.isoformat(),
                        "temporal_kind": "claim",
                    }
                    if historical_state is not None else {}
                ),
            },
            capability_snapshot=self._manifest.capabilities,
            bundle_id=bundle_id,
            request_id=query.request_id,
        )
        if query.trace_enabled:
            versions = {claim.id: claim.version for claim in selected_state}
            versions.update(
                {
                    item.id: int(item.metadata.get("version", 1))
                    for item in selected
                }
            )
            trace = RetrievalTrace(
                scope=query.scope,
                request_id=query.request_id,
                bundle_id=bundle_id,
                returned_memory_ids=tuple(
                    [claim.id for claim in selected_state] + [item.id for item in selected]
                ),
                returned_versions=versions,
                policy_version=query.policy_version,
                token_budget=query.token_budget,
                token_estimate=used_tokens,
                candidate_count=len(candidates),
                selected_count=len(selected_state) + len(selected),
                truncated=(
                    len(selected_state) < len(current) or len(selected) < len(candidates)
                ),
                run_id=query.run_id,
                idempotency_key=query.request_id,
                delivery_stage="pre_delivery",
            )
            async with serving_write(self._repository) as uow:
                bundle = replace(bundle, bundle_id=await persist_trace(uow, trace))
        # This is deliberately the last awaited boundary. Reranking, context
        # expansion and even trace persistence can yield to a completed erase.
        # Native adapters authorize all selected evidence in one new snapshot;
        # do not perform more I/O after it or reuse the pre-guard Python objects.
        return await self._finalize_retrieval(query, bundle, reader_budget=reader_budget)

    async def propose(self, proposal: MemoryProposal) -> ProposalResult:
        async with self.serving_access(proposal.scope):
            async with serving_write(self._repository) as uow:
                return await self._propose_in_uow(uow, proposal)

    async def _propose_in_uow(
        self,
        uow: ProposalTransaction,
        proposal: MemoryProposal,
    ) -> ProposalResult:
        if proposal.key.startswith(ATOM_PREFIX):
            raise ValueError("atom keys are reserved for typed admission")
        claim_scope = proposal.scope.project(proposal.scope_level)
        replay_reader = getattr(uow, "find_proposal_result_for", None)
        if callable(replay_reader):
            existing = await replay_reader(proposal)
        else:
            existing = await uow.find_proposal_result(proposal.id)
            if existing is not None:
                # Legacy adapters cannot prove ownership or payload identity.
                # New requests still work, but cached results must fail closed.
                raise ValueError("provider cannot validate proposal replay identity")
        if existing is not None:
            return existing

        if not await uow.events_exist(proposal.scope, proposal.source_event_ids):
            result = ProposalResult(
                proposal_id=proposal.id,
                status=ProposalStatus.REJECTED,
                reason="source evidence is missing or outside the authorized scope",
            )
            await uow.save_proposal(proposal, result)
            return result

        previous = await uow.find_current_claim(claim_scope, proposal.key)
        actual_version = previous.version if previous else 0
        if actual_version != proposal.expected_version:
            result = ProposalResult(
                proposal_id=proposal.id,
                status=ProposalStatus.CONFLICT,
                claim_id=previous.id if previous else None,
                reason=(
                    f"expected version {proposal.expected_version}, "
                    f"current version {actual_version}"
                ),
            )
            await uow.save_proposal(proposal, result)
            return result

        if proposal.operation is ClaimProposalOperation.CONFLICT:
            result = ProposalResult(
                proposal_id=proposal.id,
                status=ProposalStatus.CONFLICT,
                claim_id=previous.id if previous else None,
                reason=proposal.reason or "consolidator reported conflicting evidence",
            )
            await uow.save_proposal(proposal, result)
            return result

        same_value = previous is not None and (
            _canonical_value(previous.value) == _canonical_value(proposal.value)
        )
        merge_effective = same_value
        effective_check = getattr(uow, "claim_is_effective", None)
        if (proposal.operation is ClaimProposalOperation.MERGE and same_value
                and callable(effective_check)):
            merge_effective = await effective_check(previous, proposal.valid_from or utc_now())
        invalid_operation = (
            proposal.operation is ClaimProposalOperation.MERGE and not merge_effective
        ) or (
            proposal.operation is ClaimProposalOperation.SUPERSEDE
            and (previous is None or same_value)
        )
        if invalid_operation:
            result = ProposalResult(
                proposal_id=proposal.id,
                status=ProposalStatus.CONFLICT,
                claim_id=previous.id if previous else None,
                reason=f"invalid {proposal.operation.value} proposal for current state",
            )
            await uow.save_proposal(proposal, result)
            return result

        audit_event = MemoryEvent(
            id=str(uuid5(NAMESPACE_URL, f"proposal-event:{proposal.id}")),
            scope=proposal.scope,
            event_type="memory.proposal.accepted",
            content=proposal.text,
            metadata={
                "proposal_id": proposal.id,
                "operation": proposal.operation.value,
                "source_event_ids": proposal.source_event_ids,
            },
            idempotency_key=f"proposal:{proposal.id}",
            actor=proposal.actor,
        )
        await uow.append_event(audit_event)
        if proposal.operation is ClaimProposalOperation.MERGE:
            for source_event_id in (*proposal.source_event_ids, audit_event.id):
                await uow.add_claim_source(previous.id, source_event_id)
            result = ProposalResult(
                proposal_id=proposal.id,
                status=ProposalStatus.ACCEPTED,
                claim_id=previous.id,
            )
            await uow.save_proposal(proposal, result)
            return result
        draft = ClaimDraft(
            key=proposal.key,
            value=proposal.value,
            text=proposal.text,
            confidence=proposal.confidence,
            importance=proposal.importance,
            scope_level=proposal.scope_level,
            valid_from=proposal.valid_from or audit_event.occurred_at,
            provenance=Provenance(
                source_event_ids=(*proposal.source_event_ids, audit_event.id),
                extractor="MemoryProposal",
                provider=self._manifest.name,
            ),
        )
        claim, delta, superseded = await self._apply_claim(uow, audit_event, draft)
        if delta:
            await uow.save_state_delta(delta)
        result = ProposalResult(
            proposal_id=proposal.id,
            status=ProposalStatus.ACCEPTED,
            claim_id=claim.id,
            state_delta_id=delta.id if delta else None,
            superseded_claim_id=superseded,
        )
        await uow.save_proposal(proposal, result)
        return result

    async def commit_consolidation(
        self,
        result: ConsolidationResult,
    ) -> tuple[ProposalResult, ...]:
        async with self.serving_access(None):
            async with serving_write(self._repository) as uow:
                sourced = (*result.claims, *result.episodes, *result.procedures)
                for item in sourced:
                    source_event_ids = (
                        item.source_event_ids
                        if isinstance(item, MemoryProposal)
                        else item.provenance.source_event_ids
                    )
                    if not source_event_ids or not await uow.events_exist(
                        item.scope, source_event_ids
                    ):
                        raise ValueError(
                            "source evidence is missing or outside the authorized scope"
                        )
                proposal_results = tuple(
                    [await self._propose_in_uow(uow, proposal) for proposal in result.claims]
                )
                for episode in result.episodes:
                    await uow.save_episode(episode)
                for procedure in result.procedures:
                    await uow.save_procedure(procedure)
                return proposal_results

    async def record_episode(self, episode: Episode) -> str:
        async with self.serving_access(episode.scope):
            async with serving_write(self._repository) as uow:
                if not episode.provenance.source_event_ids or not await uow.events_exist(
                    episode.scope, episode.provenance.source_event_ids
                ):
                    raise ValueError("source evidence is missing or outside the authorized scope")
                await uow.save_episode(episode)
            return episode.id

    async def publish_procedure(self, procedure: Procedure) -> str:
        async with self.serving_access(procedure.scope):
            async with serving_write(self._repository) as uow:
                if not procedure.provenance.source_event_ids or not await uow.events_exist(
                    procedure.scope, procedure.provenance.source_event_ids
                ):
                    raise ValueError("source evidence is missing or outside the authorized scope")
                await uow.save_procedure(procedure)
            return procedure.id

    async def write_block(self, block: MemoryBlock, expected_version: int = 0) -> MemoryBlock:
        async with self.serving_access(block.scope):
            self._require_block_capability()
            if expected_version < 0:
                raise ValueError("expected_version must be zero or greater")
            if _token_estimate(f"{block.title}\n{block.content}") > block.token_budget:
                raise ValueError("memory block content exceeds its token_budget")
            candidate = replace(
                block,
                provenance=replace(block.provenance, source_event_ids=block.event_ids),
            )
            async with serving_write(self._repository) as uow:
                if not await uow.events_exist(block.scope, block.event_ids):
                    raise ValueError("source evidence is missing or outside the authorized scope")
                return await uow.save_block(candidate, expected_version)

    async def read_block(self, scope: MemoryScope, block_id: str) -> MemoryBlock | None:
        self._require_block_capability()
        async with self.serving_access(scope):
            return await self._repository.read_block(scope, block_id)

    async def search_blocks(
        self,
        scope: MemoryScope,
        text: str,
        channels: Sequence[MemoryChannel] = (),
        limit: int = 8,
    ) -> tuple[MemoryBlock, ...]:
        self._require_block_capability()
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        selected_channels = tuple(channels) or tuple(MemoryChannel)
        async with self.serving_access(scope):
            blocks = await self._repository.search_blocks(scope, text, selected_channels, limit)
            return tuple(blocks)

    async def record_decision(self, decision: DecisionRecord) -> str:
        return await self._record_feedback(decision, "decision")

    async def record_outcome(self, outcome: OutcomeEvent) -> str:
        return await self._record_feedback(
            outcome,
            "outcome",
            parent_id=outcome.decision_id,
            parent_type="decision",
        )

    async def record_evaluation(self, evaluation: EvaluationRecord) -> str:
        return await self._record_feedback(
            evaluation,
            "evaluation",
            parent_id=evaluation.outcome_id,
            parent_type="outcome",
        )

    async def record_reward(self, reward: RewardSignal) -> str:
        parent_id = reward.evaluation_id or reward.outcome_id
        parent_type = "evaluation" if reward.evaluation_id else "outcome"
        return await self._record_feedback(
            reward,
            "reward",
            parent_id=parent_id,
            parent_type=parent_type,
        )

    async def _record_feedback(
        self,
        record: DecisionRecord | OutcomeEvent | EvaluationRecord | RewardSignal,
        record_type: str,
        *,
        parent_id: str | None = None,
        parent_type: str | None = None,
    ) -> str:
        payload = asdict(record)
        comparable = self._feedback_comparable(payload)
        if (
            isinstance(record, EvaluationRecord)
            and self._trusted_evaluator_ids is not None
            and record.evaluator_id not in self._trusted_evaluator_ids
        ):
            raise ValueError("evaluation source is not authorized by the host")
        async with self.serving_access(record.scope), serving_write(self._repository) as uow:
            if record_type == "decision" and isinstance(record, DecisionRecord):
                await self._validate_decision_bundle(uow, record)
            existing = await uow.find_feedback_record(record.id, record_type)
            if existing is not None:
                self._validate_feedback_identity(record, comparable, existing)
                return str(existing["id"])

            idempotency_key = getattr(record, "idempotency_key", None)
            if idempotency_key:
                duplicate = await uow.find_feedback_by_idempotency(
                    record.scope, record_type, idempotency_key
                )
                if duplicate is not None:
                    self._validate_feedback_identity(record, comparable, duplicate)
                    return str(duplicate["id"])

            status = FeedbackStatus.ACCEPTED
            if parent_id and parent_type:
                parent = await uow.find_feedback_record(parent_id, parent_type)
                if parent is None:
                    status = FeedbackStatus.PENDING
                elif parent["partition_key"] != record.scope.partition_key():
                    raise ValueError("feedback parent reference is outside the authorized scope")
                elif parent["feedback_status"] != FeedbackStatus.ACCEPTED:
                    status = FeedbackStatus.PENDING

            if (
                status == FeedbackStatus.PENDING
                and await uow.pending_feedback_count(record.scope)
                >= self.MAX_PENDING_FEEDBACK_PER_SCOPE
            ):
                raise ValueError("pending feedback capacity exceeded for this scope")

            corrects_id = getattr(record, "corrects_id", None)
            if corrects_id:
                corrected = await uow.find_feedback_record(corrects_id, record_type)
                if (
                    corrected is None
                    or corrected["partition_key"] != record.scope.partition_key()
                ):
                    raise ValueError("corrected feedback is missing or outside authorized scope")

            replacements: dict[str, object] = {"feedback_status": status}
            if status == FeedbackStatus.PENDING and hasattr(record, "expires_at"):
                expires_at = getattr(record, "expires_at", None)
                replacements["expires_at"] = expires_at or (utc_now() + timedelta(hours=24))
            stored = replace(record, **replacements)
            if record_type == "decision":
                await uow.save_decision(stored)
            elif record_type == "outcome":
                await uow.save_outcome(stored)
            elif record_type == "evaluation":
                await uow.save_evaluation(stored)
            else:
                await uow.save_reward(stored)

            if corrects_id:
                await uow.supersede_feedback(record.scope, corrects_id)
            if status == FeedbackStatus.ACCEPTED:
                frontier = [record.id]
                while frontier:
                    frontier.extend(
                        await uow.activate_pending_children(record.scope, frontier.pop())
                    )
        return record.id

    async def feedback_status(
        self, scope: MemoryScope, record_id: str, record_type: str
    ) -> FeedbackReceipt | None:
        if record_type not in {"retrieval", "decision", "outcome", "evaluation", "reward"}:
            raise ValueError("unsupported feedback record_type")
        async with self.serving_access(scope), self._repository.unit_of_work() as uow:
            record = await uow.find_feedback_record(record_id, record_type)
            if record is None or record["partition_key"] != scope.partition_key():
                return None
        return self._feedback_receipt(record)

    async def feedback_history(
        self,
        scope: MemoryScope,
        record_type: str,
        limit: int = 50,
        cursor: str | None = None,
    ) -> FeedbackPage:
        if record_type not in {"retrieval", "decision", "outcome", "evaluation", "reward"}:
            raise ValueError("unsupported feedback record_type")
        if not 1 <= limit <= 100:
            raise ValueError("feedback page limit must be between 1 and 100")
        async with self.serving_access(scope):
            rows = await self._repository.list_feedback(scope, record_type, limit + 1, cursor)
        page_rows = rows[:limit]
        items = tuple(self._feedback_receipt(row) for row in page_rows)
        next_cursor = items[-1].record_id if len(rows) > limit and items else None
        return FeedbackPage(items=items, next_cursor=next_cursor)

    @staticmethod
    def _feedback_receipt(record: Mapping[str, object]) -> FeedbackReceipt:
        return FeedbackReceipt(
            record_id=str(record["id"]),
            record_type=str(record["record_type"]),
            status=FeedbackStatus(str(record["feedback_status"])),
            parent_id=str(record["parent_id"]) if record["parent_id"] else None,
            idempotency_key=(
                str(record["idempotency_key"]) if record["idempotency_key"] else None
            ),
            corrects_id=str(record["corrects_id"]) if record["corrects_id"] else None,
            expires_at=record["expires_at"] if isinstance(record["expires_at"], datetime) else None,
        )

    @staticmethod
    async def _validate_decision_bundle(
        uow: MemoryUnitOfWork, decision: DecisionRecord
    ) -> None:
        if decision.bundle_id is None:
            return
        trace = await uow.find_feedback_record(decision.bundle_id, "retrieval")
        if trace is None or trace["partition_key"] != decision.scope.partition_key():
            raise ValueError("retrieval bundle is missing or outside the authorized scope")
        payload = trace.get("payload")
        if not isinstance(payload, dict):
            raise RuntimeError("stored retrieval trace payload is invalid")
        returned = set(map(str, payload.get("returned_memory_ids", ())))
        used = set(decision.memory_ids) | set(decision.procedure_ids)
        if decision.memory_usage == MemoryUsage.CONFIRMED and not used <= returned:
            raise ValueError("confirmed memory references are not present in the bundle")

    @staticmethod
    def _validate_feedback_identity(
        record: DecisionRecord | OutcomeEvent | EvaluationRecord | RewardSignal,
        comparable: dict[str, Any],
        existing: Mapping[str, object],
    ) -> None:
        if existing["partition_key"] != record.scope.partition_key():
            raise ValueError("feedback id is already used outside the authorized scope")
        stored_payload = existing.get("payload")
        if not isinstance(stored_payload, dict):
            raise RuntimeError("stored feedback payload is invalid")
        stored_comparable = MemoryKernel._feedback_comparable(stored_payload)
        if canonical_json(stored_comparable) != canonical_json(comparable):
            raise ValueError("feedback idempotency conflict: payload differs")

    @staticmethod
    def _feedback_comparable(payload: Mapping[str, object]) -> dict[str, object]:
        comparable = dict(payload)
        if comparable.get("policy_details") is None:
            comparable.pop("policy_details", None)  # Pre-policy feedback remains replayable.
        for generated in (
            "id",
            "created_at",
            "occurred_at",
            "feedback_status",
            "expires_at",
        ):
            comparable.pop(generated, None)
        return comparable

    async def forget(self, request: ForgetRequest) -> ForgetResult:
        async with self.serving_access(request.scope):
            forget = getattr(self._repository, "guarded_forget", self._repository.forget)
            result = await forget(request)
            if self._consolidation_scheduler is not None:
                try:
                    await self._consolidation_scheduler.cancel_forget(request)
                except Exception:
                    pass
                await drain_consolidation_cancellations(
                    self._repository,
                    self._consolidation_scheduler,
                    limit=64,
                )
            return result

    async def forget_block(
        self,
        scope: MemoryScope,
        block_id: str,
        mode: ForgetMode = ForgetMode.ARCHIVE,
    ) -> ForgetResult:
        async with self.serving_access(scope):
            self._require_block_capability()
            forget = getattr(self._repository, "guarded_forget_block", None)
            if forget is None:
                raise NotImplementedError("repository lacks atomic block deletion")
            return await forget(ForgetRequest(scope=scope, memory_ids=(block_id,), mode=mode))

    def manifest(self) -> ProviderManifest:
        return self._manifest

    @property
    def consolidation_scheduler(self) -> ConsolidationScheduler | None:
        """Return the optional scheduler so a host can run its worker separately."""
        return self._consolidation_scheduler

    def _require_block_capability(self) -> None:
        if not self._manifest.capabilities.memory_blocks:
            raise NotImplementedError("the selected memory provider does not support memory blocks")
