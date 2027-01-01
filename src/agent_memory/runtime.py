from __future__ import annotations

import asyncio
from collections.abc import Collection, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime
from inspect import isawaitable
from json import dumps
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from .consolidation.admission import AdmissionPolicy
from .consolidation.atom_extraction import AtomExtractionPipeline
from .domain import (
    AdmissionReceipt,
    AtomDraft,
    AtomExtractionReceipt,
    Claim,
    DecisionRecord,
    Episode,
    EvaluationRecord,
    FeedbackPage,
    FeedbackReceipt,
    ForgetMode,
    ForgetRequest,
    ForgetResult,
    IngestResult,
    MemoryBlock,
    MemoryBundle,
    MemoryChannel,
    MemoryEvent,
    MemoryProposal,
    MemoryQuery,
    MemoryScope,
    MemoryUsage,
    OutcomeEvent,
    OutcomeStatus,
    Procedure,
    ProposalResult,
    RewardSignal,
    SourceAuthority,
)
from .extensions.loader import LoadedPlugin
from .extensions.protocol import ConsolidationResult, RetrievalCandidate
from .extensions.registry import PluginKind, PluginRegistry
from .operations.restore_readiness import RestoreReadiness
from .ports import (
    ClaimExtractor,
    ConsolidationScheduler,
    EmbeddingProvider,
    MemoryPolicy,
    MemoryProvider,
    Reranker,
    supports_pipeline_guard,
)
from .reader import ReaderProfile
from .retrieval.fact_lookup import FactAnswer, FactGroup
from .retrieval.governed import RecallPipeline
from .retrieval.lossless_packing import LosslessBudget


@dataclass(frozen=True, slots=True)
class MemoryLimits:
    max_event_characters: int = 32_000
    max_metadata_bytes: int = 64_000
    max_claims_per_event: int = 32
    max_recall_items: int = 8
    max_context_tokens: int = 1_200
    max_state_claims: int = 64

    def __post_init__(self) -> None:
        values = (
            self.max_event_characters,
            self.max_metadata_bytes,
            self.max_claims_per_event,
            self.max_recall_items,
            self.max_context_tokens,
            self.max_state_claims,
        )
        if any(value < 1 for value in values):
            raise ValueError("all memory limits must be positive")
        if self.max_context_tokens < 64:
            raise ValueError("max_context_tokens must be at least 64")
        if self.max_recall_items > 100:
            raise ValueError("max_recall_items cannot exceed the protocol limit of 100")


class AgentMemory:
    """Zero-config bounded facade over a lazily selected MemoryProvider."""

    __slots__ = ("_provider", "_recall_pipeline", "scope", "limits", "_initialized",
                 "_require_delivery_guard", "_reader_profile", "_default_limits")

    def __init__(
        self,
        provider: MemoryProvider,
        scope: MemoryScope,
        *,
        limits: MemoryLimits | None = None,
        recall_pipeline: RecallPipeline | None = None,
        require_delivery_guard: bool = False,
        reader_profile: ReaderProfile | None = None,
    ) -> None:
        if type(require_delivery_guard) is not bool:
            raise ValueError("require_delivery_guard must be a bool")
        if getattr(recall_pipeline, "requires_delivery_guard", False) is True:
            require_delivery_guard = True
        if require_delivery_guard:
            from .extensions.provider_contract import validate_provider
            validate_provider(provider, require_delivery_guard=True)
        self._require_delivery_guard = require_delivery_guard
        self._provider = provider
        self._recall_pipeline = recall_pipeline
        self.scope = scope
        self.limits = limits or MemoryLimits()
        self._default_limits = self.limits if limits is None else None
        if reader_profile is not None and type(reader_profile) is not ReaderProfile:
            raise TypeError("reader_profile must be a ReaderProfile")
        self._reader_profile = reader_profile
        self._initialized = False

    @classmethod
    def local(
        cls,
        database_path: str | Path = "agent-memory.db",
        *,
        scope: MemoryScope | None = None,
        limits: MemoryLimits | None = None,
        extractor: ClaimExtractor | None = None,
        policy: MemoryPolicy | None = None,
        reranker: Reranker | None = None,
        embedding_provider: EmbeddingProvider | None = None,
        trusted_evaluator_ids: Collection[str] | None = None,
        recall_pipeline: RecallPipeline | None = None,
        enable_source_context: bool = True,
        consolidation_scheduler: ConsolidationScheduler | None = None,
        enable_query_facets: bool = False,
        packing_version: str = "v2",
        passage_reranker: Reranker | None = None,
        lossless_packing_budget: LosslessBudget | None = None,
        fact_questions: Mapping[str, FactGroup] | None = None,
        restore_readiness: RestoreReadiness | None = None,
        require_delivery_guard: bool = False,
        reader_profile: ReaderProfile | None = None,
    ) -> AgentMemory:
        return cls(
            PluginRegistry().create_provider(
                "sqlite",
                database_path=database_path,
                extractor=extractor,
                policy=policy,
                reranker=reranker,
                embedding_provider=embedding_provider,
                trusted_evaluator_ids=trusted_evaluator_ids,
                enable_source_context=enable_source_context,
                consolidation_scheduler=consolidation_scheduler,
                enable_query_facets=enable_query_facets,
                packing_version=packing_version,
                passage_reranker=passage_reranker,
                lossless_packing_budget=lossless_packing_budget,
                fact_questions=fact_questions,
                restore_readiness=restore_readiness,
                require_delivery_guard=require_delivery_guard,
            ),
            scope or MemoryScope(tenant_id="local", session_id="default"),
            limits=limits,
            recall_pipeline=recall_pipeline,
            reader_profile=reader_profile,
            require_delivery_guard=require_delivery_guard,
        )

    @classmethod
    def from_plugin(
        cls,
        name: str,
        *,
        scope: MemoryScope,
        limits: MemoryLimits | None = None,
        recall_pipeline: RecallPipeline | None = None,
        require_delivery_guard: bool = False,
        reader_profile: ReaderProfile | None = None,
        **config: Any,
    ) -> AgentMemory:
        return cls(
            PluginRegistry().create_provider(name, **config),
            scope,
            limits=limits,
            recall_pipeline=recall_pipeline,
            reader_profile=reader_profile,
            require_delivery_guard=require_delivery_guard,
        )

    @property
    def provider(self) -> MemoryProvider:
        return self._provider

    async def initialize(self) -> Self:
        if not self._initialized:
            await self._provider.initialize()
            self._initialized = True
        return self

    async def __aenter__(self) -> Self:
        return await self.initialize()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        close = getattr(self._provider, "close", None)
        if callable(close):
            result = close()
            if isawaitable(result):
                await result

    async def observe(
        self, content: str, *, idempotency_key: str | None = None,
        source_uri: str | None = None, actor: str | None = None,
        event_type: str | None = None,
        pipeline: AtomExtractionPipeline | None = None,
        authority: SourceAuthority | None = None, policy: AdmissionPolicy | None = None,
    ) -> IngestResult | AtomExtractionReceipt:
        """Choose one write path. Typed observation requires a complete trusted binding.

        Ordinary observation has the same defaults and retry identity as remember.
        An explicit event_type selects the ordinary extractor's event contract.
        A typed observation is one atomic extraction, never a second generic write.
        """
        self._require_initialized()
        if pipeline is None and authority is None and policy is None:
            if event_type is not None and (type(event_type) is not str or not event_type.strip()):
                raise ValueError("ordinary observation requires a nonempty event_type")
            return await self.remember(
                content, event_type="agent.memory" if event_type is None else event_type,
                idempotency_key=idempotency_key, source_uri=source_uri,
                actor="agent" if actor is None else actor,
            )
        if event_type is not None:
            raise ValueError("typed observation cannot override event_type")
        if not (isinstance(pipeline, AtomExtractionPipeline)
                and isinstance(authority, SourceAuthority) and isinstance(policy, AdmissionPolicy)):
            raise ValueError("typed observation requires pipeline, authority and policy")
        return await self.extract_atoms(
            content, pipeline=pipeline, authority=authority, policy=policy,
            idempotency_key=idempotency_key, source_uri=source_uri,
            actor="user" if actor is None else actor,
        )

    async def consolidate(self, result: ConsolidationResult) -> tuple[ProposalResult, ...]:
        """Commit a trusted host's bounded, same-scope batch, not raw model output.

        Native commit rechecks live sources in the transaction. The return value
        contains claim decisions only. Episodes and procedures have no claim IDs.
        """
        self._require_initialized()
        if type(result) is not ConsolidationResult:
            raise TypeError("a host ConsolidationResult is required")
        if result.claim_evidence_updates or result.procedure_rejections:
            raise ValueError("non-publishable consolidation records must be handled by the host")
        batches = ((result.claims, MemoryProposal), (result.episodes, Episode),
                   (result.procedures, Procedure))
        if any(type(items) is not tuple for items, _ in batches):
            raise TypeError("consolidation batches must be immutable tuples")
        if not 1 <= sum(len(items) for items, _ in batches) <= self.limits.max_claims_per_event:
            raise ValueError("empty or oversized consolidation batch")
        for items, kind in batches:
            for item in items:
                if type(item) is not kind or item.scope != self.scope:
                    raise ValueError("invalid consolidation item or scope")
                if kind is MemoryProposal and item.scope.project(item.scope_level) != self.scope:
                    raise ValueError("consolidation cannot widen the active scope")
        commit = getattr(self._provider, "commit_consolidation", None)
        if not callable(commit):
            raise NotImplementedError("provider does not support transactional consolidation")
        async with self._serving_access():
            return await commit(result)

    async def remember(
        self,
        content: str,
        *,
        event_type: str = "agent.memory",
        claims: Sequence[Mapping[str, Any]] = (),
        metadata: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
        source_uri: str | None = None,
        actor: str = "agent",
    ) -> IngestResult:
        self._require_initialized()
        if len(content) > self.limits.max_event_characters:
            raise ValueError("event exceeds max_event_characters")
        if len(claims) > self.limits.max_claims_per_event:
            raise ValueError("event exceeds max_claims_per_event")
        combined = dict(metadata or {})
        if claims:
            combined["claims"] = [dict(claim) for claim in claims]
        metadata_size = len(dumps(combined, ensure_ascii=False, default=str).encode("utf-8"))
        if metadata_size > self.limits.max_metadata_bytes:
            raise ValueError("event metadata exceeds max_metadata_bytes")
        return await self._provider.ingest_event(
            MemoryEvent(
                scope=self.scope,
                event_type=event_type,
                content=content,
                metadata=combined,
                idempotency_key=idempotency_key,
                source_uri=source_uri,
                actor=actor,
            )
        )

    async def remember_fact(
        self, question: str, value: str, *, valid_from: datetime, idempotency_key: str,
        corrects_id: str | None = None, actor: str = "agent",
    ) -> IngestResult:
        """Record a host-supplied text value. Correct a previous claim by its claim ID."""
        self._require_initialized()
        write = getattr(self._provider, "ingest_fact", None)
        if not callable(write):
            raise NotImplementedError("provider does not support registered fact writes")
        if not isinstance(value, str) or not value.strip():
            raise ValueError("registered fact value must be nonempty text")
        if len(value) > self.limits.max_event_characters:
            raise ValueError("event exceeds max_event_characters")
        return await write(
            self.scope, question, value, valid_from=valid_from, corrects_id=corrects_id,
            idempotency_key=idempotency_key, actor=actor,
            max_metadata_bytes=self.limits.max_metadata_bytes,
        )

    async def recall(
        self,
        text: str,
        *,
        limit: int | None = None,
        token_budget: int | None = None,
        valid_at: datetime | None = None,
        known_at: datetime | None = None,
        reader_profile: ReaderProfile | None = None,
    ) -> MemoryBundle:
        self._require_initialized()
        if (
            (valid_at is not None or known_at is not None)
            and not self._provider.manifest().capabilities.bitemporal_claims
        ):
            raise NotImplementedError("provider does not support bitemporal claims")
        bounded_limit = min(limit or self.limits.max_recall_items, self.limits.max_recall_items)
        reader = self._reader_profile if reader_profile is None else reader_profile
        if reader is None:
            bounded_tokens = min(token_budget or self.limits.max_context_tokens, self.limits.max_context_tokens)
        else:
            if type(reader) is not ReaderProfile:
                raise TypeError("reader_profile must be a ReaderProfile")
            from .extensions.provider_contract import validate_provider
            validate_provider(self._provider, require_delivery_guard=True)
            host_limit = None if self.limits is self._default_limits else self.limits.max_context_tokens
            base, bounded_tokens = reader.budget(text, host_limit, token_budget)
        query = MemoryQuery(
            scope=self.scope,
            text=text,
            limit=max(1, bounded_limit),
            token_budget=max(64, bounded_tokens),
            valid_at=valid_at,
            known_at=known_at,
        )
        bundle = await self._recall_query(query, require_delivery_guard=reader is not None)
        if reader is not None:
            options = getattr(self._provider, "retrieval_options", None)
            return reader.finalize(text, bundle, base, bounded_tokens,
                                   lossless=getattr(options, "lossless_packing_budget", None))
        return bundle

    async def _recall_query(self, query: MemoryQuery, *, require_delivery_guard=False) -> MemoryBundle:
        handles_fact = getattr(self._provider, "handles_fact_question", None)
        if (self._recall_pipeline is None or query.valid_at is not None or query.known_at is not None
                or (callable(handles_fact) and handles_fact(query.text))):
            bundle = await self._provider.retrieve(query)
        else:
            async with self._serving_access():
                current_state = await self.state()
                bundle = await self._recall_pipeline.retrieve(query, current_state)
                if supports_pipeline_guard(self._provider):
                    bundle = await self._provider.guard_pipeline_delivery(query, bundle)
                elif self._require_delivery_guard or require_delivery_guard:
                    raise RuntimeError("required final delivery guard is unavailable")
                else:
                    guard = getattr(self._provider, "guard_admission_bundle", None)
                    if callable(guard):
                        bundle = await guard(self.scope, bundle)
        if self._require_delivery_guard or require_delivery_guard:
            from .retrieval.delivery_guard import require_validated_delivery
            require_validated_delivery(bundle)
        return bundle

    async def _evidence_candidates(self, text):
        guard = getattr(self._provider, "guard_native_delivery", None)
        if not callable(guard):
            raise NotImplementedError("native evidence revalidation required")
        handles = getattr(self._provider, "handles_fact_question", None)
        if callable(handles) and handles(text):
            raise ValueError("registered questions require recall_fact")
        query = MemoryQuery(self.scope, text, limit=self.limits.max_recall_items,
                            token_budget=self.limits.max_context_tokens)
        retrieve = getattr(self._provider, "retrieve_event_candidates", None)
        if self._recall_pipeline is None and callable(retrieve):
            bundle = await retrieve(query)
        else:
            bundle = await self._recall_query(query)
        return query, bundle, guard

    async def prepare_evidence(self, text: str, premises=None, *, reader, input_budget=None,
                               item_limit: int = 8):
        """Prepare sources without invoking the Reader. Only declared alternatives can be covered.

        A ranked packet is partial evidence, never a proof of truth or absence.
        Any later model dispatch requires fresh authorization and source checks.
        """
        from .model_execution import BoundReader
        from .retrieval.delivery_guard import snapshot_delivery_bundle
        from .retrieval.minimum_evidence import EvidencePacket, minimum_evidence, still_available
        from .retrieval.premise_discovery import ranked_evidence

        self._require_initialized()
        if type(reader) is not BoundReader:
            raise TypeError("reader must be bound by ModelRuntime")
        budget = reader.exact_input_budget if input_budget is None else input_budget
        if type(budget) is not int or not 1 <= budget <= reader.exact_input_budget:
            raise ValueError("invalid evidence input budget")
        query, bundle, guard = await self._evidence_candidates(text)
        snapshot = snapshot_delivery_bundle(bundle)
        limits = dict(count_input=reader.evidence_counter(query, budget),
                      input_budget=budget, item_limit=item_limit)
        packet = (ranked_evidence(text, snapshot, **limits) if premises is None
                  else minimum_evidence(snapshot, text, premises, **limits))
        if packet.citations and not await still_available(guard, query, snapshot):
            return EvidencePacket("delivery_changed")
        return packet

    async def answer_from_evidence(
        self, text: str, premises=None, *, reader, discover: bool = False, selector=None,
        item_limit: int = 8, search_limit: int = 1024,
    ):
        """Answer a current event question with a ModelRuntime-bound reader.

        MemoryLimits bounds candidate recall independently of the reader route.
        Pass trusted alternatives or opt into question-driven discovery. A
        discovered answer is only a proposal over the current candidate pool.
        An optional selector returns a one-based ordinal or abstains. It
        uses its own route within the final Reader's total input budget.
        """
        from .model_execution import BoundReader

        self._require_initialized()
        if type(discover) is not bool or discover != (premises is None):
            raise ValueError("provide premises or use discover=True, exclusively")
        if type(reader) is not BoundReader:
            raise TypeError("reader must be bound by ModelRuntime")
        if selector is not None and (not discover or type(selector) is not BoundReader):
            raise TypeError("selector requires discovery and a ModelRuntime binding")
        query, bundle, guard = await self._evidence_candidates(text)
        usage = {}
        remaining = None
        if discover:
            from .retrieval.delivery_guard import snapshot_delivery_bundle
            from .retrieval.minimum_evidence import EvidenceAnswer
            from .retrieval.premise_discovery import discover_premises

            if selector is not None:
                bundle = snapshot_delivery_bundle(bundle)
            discovery = discover_premises(text, bundle, allow_semantic=selector is not None)
            premises = discovery.premises
            if selector is not None and discovery.nominees:
                remaining = reader.exact_input_budget
                # Reserve at least one input token for the final answer request.
                cap = min(selector.exact_input_budget, max(0, remaining - 1))
                choice = await selector.read_evidence(
                    query, bundle, ((discovery.nominees,),), guard=guard,
                    item_limit=item_limit, search_limit=search_limit, input_budget=cap,
                )
                usage = dict(selector_calls=choice.model_calls, selector_counted_input=choice.counted_input,
                             selector_input_tokens=choice.input_tokens,
                             selector_output_tokens=choice.output_tokens)
                if choice.status != "answered":
                    return EvidenceAnswer(choice.status, premise_source="selector", **usage)
                remaining -= max(choice.counted_input, choice.input_tokens or 0)
                allowed = {str(i): ref for i, ref in enumerate(choice.citations, 1)}
                if choice.answer not in allowed:
                    return EvidenceAnswer("invalid_selection", premise_source="selector", **usage)
                premises = (((allowed[choice.answer],),),)
            if not premises:
                return EvidenceAnswer(discovery.status, premise_source="discovered")
        result = await reader.read_evidence(
            query, bundle, premises, guard=guard, item_limit=item_limit, search_limit=search_limit,
            input_budget=remaining,
        )
        if not discover:
            return result
        return replace(result, premise_source="selector" if usage else "discovered", **usage,
                       status="proposed" if result.status == "answered" else result.status)

    async def recall_fact(
        self, text: str, *, token_budget: int | None = None,
        valid_at: datetime | None = None, known_at: datetime | None = None,
    ) -> FactAnswer:
        """Return the registered value or its explicit unknown/conflict status."""
        self._require_initialized()
        handles = getattr(self._provider, "handles_fact_question", None)
        if not callable(handles) or not handles(text):
            raise ValueError("registered fact question required")
        bundle = await self.recall(text, limit=1, token_budget=token_budget,
                                   valid_at=valid_at, known_at=known_at)
        return FactAnswer.from_bundle(bundle)

    def _serving_access(self):
        access = getattr(self._provider, "serving_access", None)
        return access(self.scope) if access is not None else nullcontext()

    async def extract_atoms(
        self, content: str, *, pipeline: AtomExtractionPipeline,
        authority: SourceAuthority, policy: AdmissionPolicy,
        idempotency_key: str | None = None, occurred_at: datetime | None = None,
        source_uri: str | None = None, actor: str = "user",
    ) -> AtomExtractionReceipt:
        """Generate, review and admit candidates; acknowledge only after commit."""
        self._require_initialized()
        if len(content) > self.limits.max_event_characters:
            raise ValueError("event exceeds max_event_characters")
        if pipeline.max_candidates > self.limits.max_claims_per_event:
            raise ValueError("pipeline exceeds max_claims_per_event")
        extract = getattr(self._provider, "extract_event", None)
        if not callable(extract):
            raise NotImplementedError("provider does not support automatic atom extraction")
        event = MemoryEvent(
            scope=self.scope, event_type="memory.atom", content=content,
            metadata={"atom_implicit_observation": occurred_at is None},
            idempotency_key=idempotency_key, source_uri=source_uri, actor=actor,
            **({"occurred_at": occurred_at} if occurred_at is not None else {}),
        )
        return await extract(event, pipeline=pipeline, authority=authority, policy=policy)

    async def extraction_status(self, idempotency_key: str) -> AtomExtractionReceipt | None:
        """Read the immutable initial extraction result; never call a model."""
        self._require_initialized()
        reader = getattr(self._provider, "extraction_status", None)
        if not callable(reader):
            raise NotImplementedError("provider does not support automatic atom extraction")
        return await reader(self.scope, idempotency_key)

    async def remember_atoms(
        self, content: str, atoms: Sequence[AtomDraft], *, authority: SourceAuthority,
        policy: AdmissionPolicy, idempotency_key: str | None = None,
        occurred_at: datetime | None = None, source_uri: str | None = None, actor: str = "user",
    ) -> AdmissionReceipt:
        """Admit explicit typed candidates under host-authenticated source authority."""
        self._require_initialized()
        if len(content) > self.limits.max_event_characters:
            raise ValueError("event exceeds max_event_characters")
        if len(atoms) > self.limits.max_claims_per_event:
            raise ValueError("event exceeds max_claims_per_event")
        admit = getattr(self._provider, "admit_event", None)
        if not callable(admit):
            raise NotImplementedError("provider does not support typed atom admission")
        event = MemoryEvent(
            scope=self.scope, event_type="memory.atom", content=content,
            metadata={"atom_implicit_observation": occurred_at is None},
            idempotency_key=idempotency_key, source_uri=source_uri, actor=actor,
            **({"occurred_at": occurred_at} if occurred_at is not None else {}),
        )
        return await admit(event, atoms, authority=authority, policy=policy)

    async def retract_atom(self, candidate_id: str, content: str, *, authority: SourceAuthority,
                           policy: AdmissionPolicy, expected_version: int, valid_to: datetime,
                           source_quote: str, occurred_at: datetime, idempotency_key: str):
        self._require_initialized()
        if len(content) > self.limits.max_event_characters:
            raise ValueError("event exceeds max_event_characters")
        operation = getattr(self._provider, "retract_atom", None)
        if not callable(operation):
            raise NotImplementedError("provider does not support atom retraction")
        event = MemoryEvent(self.scope, "memory.atom.verification", content,
                            occurred_at=occurred_at, idempotency_key=idempotency_key)
        return await operation(self.scope, candidate_id, event=event, authority=authority,
                               policy=policy, expected_version=expected_version,
                               valid_to=valid_to, source_quote=source_quote)

    async def resolve_atom(
        self, candidate_id: str, content: str, *, authority: SourceAuthority,
        policy: AdmissionPolicy, expected_version: int, accept: bool, source_quote: str,
        support_from: datetime | None = None, support_to: datetime | None = None,
        occurred_at: datetime | None = None,
    ) -> AdmissionReceipt:
        self._require_initialized()
        if len(content) > self.limits.max_event_characters:
            raise ValueError("event exceeds max_event_characters")
        resolve = getattr(self._provider, "resolve_atom", None)
        if not callable(resolve):
            raise NotImplementedError("provider does not support typed atom admission")
        event = MemoryEvent(
            scope=self.scope, event_type="memory.atom.verification", content=content,
            **({"occurred_at": occurred_at} if occurred_at is not None else {}),
        )
        return await resolve(
            self.scope, candidate_id, event=event, authority=authority, policy=policy,
            expected_version=expected_version, accept=accept, source_quote=source_quote,
            support_from=support_from, support_to=support_to,
        )

    async def atom_status(self, candidate_id: str) -> dict[str, Any] | None:
        self._require_initialized()
        reader = getattr(self._provider, "admission_status", None)
        if not callable(reader):
            raise NotImplementedError("provider does not support typed atom admission")
        return await reader(self.scope, candidate_id)

    async def atom_history(self, candidate_id: str) -> tuple[dict[str, Any], ...]:
        self._require_initialized()
        reader = getattr(self._provider, "admission_history", None)
        if not callable(reader):
            raise NotImplementedError("provider does not support typed atom admission")
        return tuple(await reader(self.scope, candidate_id))

    async def retrieve_candidates(
        self,
        text: str,
        plugin: LoadedPlugin,
        *,
        limit: int | None = None,
    ) -> tuple[RetrievalCandidate, ...]:
        """Call an explicitly loaded retriever without changing default recall."""
        self._require_initialized()
        if not isinstance(plugin, LoadedPlugin) or plugin.manifest.kind is not PluginKind.RETRIEVER:
            raise ValueError("plugin must be a loaded retriever")
        if plugin.context.scope != self.scope:
            raise ValueError("retriever scope must match the AgentMemory scope")
        if limit is not None and (type(limit) is not int or limit < 1):
            raise ValueError("limit must be a positive integer")
        limits = plugin.context.resource_limits
        bounded_limit = min(
            limit if limit is not None else self.limits.max_recall_items,
            self.limits.max_recall_items,
            limits.max_candidates,
        )
        query = MemoryQuery(
            scope=self.scope,
            text=text,
            limit=bounded_limit,
            token_budget=self.limits.max_context_tokens,
        )
        async with self._serving_access():
            candidates = await asyncio.wait_for(
                plugin.instance.retrieve(query, plugin.context),
                timeout=limits.timeout_ms / 1_000,
            )
        if not isinstance(candidates, Sequence) or isinstance(candidates, (str, bytes)):
            raise ValueError("retriever must return a sequence of candidates")
        if len(candidates) > bounded_limit or any(
            not isinstance(candidate, RetrievalCandidate) for candidate in candidates
        ):
            raise ValueError("retriever returned invalid or excessive candidates")
        return tuple(candidates)

    async def state(self) -> tuple[Claim, ...]:
        self._require_initialized()
        reader = getattr(self._provider, "get_state_bounded", None)
        claims = (
            await reader(self.scope, limit=self.limits.max_state_claims)
            if callable(reader) else await self._provider.get_state(self.scope)
        )
        return tuple(claims[: self.limits.max_state_claims])

    async def record_decision(
        self,
        action: str,
        *,
        memory_ids: Sequence[str] = (),
        procedure_ids: Sequence[str] = (),
        run_id: str | None = None,
        bundle_id: str | None = None,
        memory_usage: MemoryUsage = MemoryUsage.UNKNOWN,
        policy_version: str = "trusted-default",
        context_hash: str = "",
        idempotency_key: str | None = None,
        corrects_id: str | None = None,
        record_id: str | None = None,
    ) -> DecisionRecord:
        self._require_initialized()
        values: dict[str, Any] = {
            "scope": self.scope,
            "action": action,
            "memory_ids": tuple(memory_ids),
            "procedure_ids": tuple(procedure_ids),
            "run_id": run_id,
            "bundle_id": bundle_id,
            "memory_usage": memory_usage,
            "policy_version": policy_version,
            "context_hash": context_hash,
            "idempotency_key": idempotency_key,
            "corrects_id": corrects_id,
        }
        if record_id is not None:
            values["id"] = record_id
        record = DecisionRecord(**values)
        persisted_id = await self._provider.record_decision(record)
        return record if persisted_id == record.id else replace(record, id=persisted_id)

    async def record_outcome(
        self,
        decision_id: str,
        outcome: str,
        success: bool | None,
        *,
        score: float | None = None,
        metrics: Mapping[str, float] | None = None,
        run_id: str | None = None,
        termination_reason: str | None = None,
        outcome_status: OutcomeStatus | None = None,
        idempotency_key: str | None = None,
        corrects_id: str | None = None,
        record_id: str | None = None,
        expires_at: datetime | None = None,
    ) -> OutcomeEvent:
        self._require_initialized()
        values: dict[str, Any] = {
            "scope": self.scope,
            "decision_id": decision_id,
            "outcome": outcome,
            "success": success,
            "score": score,
            "metrics": metrics or {},
            "run_id": run_id,
            "termination_reason": termination_reason,
            "outcome_status": outcome_status,
            "idempotency_key": idempotency_key,
            "corrects_id": corrects_id,
            "expires_at": expires_at,
        }
        if record_id is not None:
            values["id"] = record_id
        record = OutcomeEvent(**values)
        persisted_id = await self._provider.record_outcome(record)
        return record if persisted_id == record.id else replace(record, id=persisted_id)

    async def record_evaluation(
        self,
        outcome_id: str,
        *,
        evaluator_id: str,
        evaluator_version: str,
        rubric_id: str,
        rubric_version: str,
        metrics: Mapping[str, float],
        evidence_digest: str,
        idempotency_key: str | None = None,
        corrects_id: str | None = None,
        record_id: str | None = None,
        expires_at: datetime | None = None,
    ) -> EvaluationRecord:
        self._require_initialized()
        values: dict[str, Any] = {
            "scope": self.scope,
            "outcome_id": outcome_id,
            "evaluator_id": evaluator_id,
            "evaluator_version": evaluator_version,
            "rubric_id": rubric_id,
            "rubric_version": rubric_version,
            "metrics": metrics,
            "evidence_digest": evidence_digest,
            "idempotency_key": idempotency_key,
            "corrects_id": corrects_id,
            "expires_at": expires_at,
        }
        if record_id is not None:
            values["id"] = record_id
        record = EvaluationRecord(**values)
        persisted_id = await self._provider.record_evaluation(record)
        return record if persisted_id == record.id else replace(record, id=persisted_id)

    async def record_reward(
        self,
        outcome_id: str,
        value: float,
        formula_version: str,
        *,
        evaluation_id: str | None = None,
        reward_definition_id: str = "legacy",
        components: Mapping[str, float] | None = None,
        idempotency_key: str | None = None,
        corrects_id: str | None = None,
        record_id: str | None = None,
        expires_at: datetime | None = None,
    ) -> RewardSignal:
        self._require_initialized()
        values: dict[str, Any] = {
            "scope": self.scope,
            "outcome_id": outcome_id,
            "value": value,
            "formula_version": formula_version,
            "evaluation_id": evaluation_id,
            "reward_definition_id": reward_definition_id,
            "components": components or {},
            "idempotency_key": idempotency_key,
            "corrects_id": corrects_id,
            "expires_at": expires_at,
        }
        if record_id is not None:
            values["id"] = record_id
        record = RewardSignal(**values)
        persisted_id = await self._provider.record_reward(record)
        return record if persisted_id == record.id else replace(record, id=persisted_id)

    async def feedback_status(
        self, record_id: str, record_type: str
    ) -> FeedbackReceipt | None:
        self._require_initialized()
        return await self._provider.feedback_status(self.scope, record_id, record_type)

    async def feedback_history(
        self, record_type: str, *, limit: int = 50, cursor: str | None = None
    ) -> FeedbackPage:
        self._require_initialized()
        return await self._provider.feedback_history(
            self.scope, record_type, limit=limit, cursor=cursor
        )

    async def write_block(self, block: MemoryBlock, *, expected_version: int = 0) -> MemoryBlock:
        self._require_initialized()
        if block.scope != self.scope:
            raise ValueError("memory block scope must match the AgentMemory scope")
        return await self._provider.write_block(block, expected_version)

    async def read_block(self, block_id: str) -> MemoryBlock | None:
        self._require_initialized()
        return await self._provider.read_block(self.scope, block_id)

    async def search_blocks(
        self,
        text: str,
        *,
        channels: Sequence[MemoryChannel] = (),
        limit: int | None = None,
    ) -> tuple[MemoryBlock, ...]:
        self._require_initialized()
        bounded_limit = min(limit or self.limits.max_recall_items, self.limits.max_recall_items)
        return await self._provider.search_blocks(
            self.scope,
            text,
            channels,
            max(1, bounded_limit),
        )

    async def forget(
        self,
        *,
        memory_ids: Sequence[str] = (),
        all_in_scope: bool = False,
        erase: bool = False,
    ) -> ForgetResult:
        self._require_initialized()
        return await self._provider.forget(
            ForgetRequest(
                scope=self.scope,
                memory_ids=tuple(memory_ids),
                all_in_scope=all_in_scope,
                mode=ForgetMode.ERASE if erase else ForgetMode.ARCHIVE,
            )
        )

    async def forget_block(self, block_id: str, *, erase: bool = False) -> ForgetResult:
        self._require_initialized()
        return await self._provider.forget_block(
            self.scope,
            block_id,
            ForgetMode.ERASE if erase else ForgetMode.ARCHIVE,
        )

    def _require_initialized(self) -> None:
        if not self._initialized:
            raise RuntimeError("use 'async with AgentMemory.local()' or await initialize() first")
