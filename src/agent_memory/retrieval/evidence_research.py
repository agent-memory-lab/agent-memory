"""Opt-in bounded evidence acquisition over governed memory retrieval.

All callbacks are trusted host adapters, not arbitrary functions supplied by a
model. Reader/planner adapters enforce CallAllowance before calling a provider;
they return typed, still-untrusted proposals. No evaluator/example dependency.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import asdict, replace
from hashlib import sha256
from time import monotonic
from types import MethodType
from uuid import uuid4

from ..domain import MemoryBundle, canonical_json
from .census import count_text
from .delivery_guard import delivery_evidence_key
from .evidence import complete_source_metadata_matches
from .evidence_proof import (
    ProvenResearchResult,
    build_research_proof,
    input_digest,
    record_refs,
    validate_proof_digest,
)
from .evidence_research_contracts import (
    CallAllowance,
    CoverageReceipt,
    EvidenceGap,
    EvidenceRecord,
    EvidenceRequirement,
    EvidenceUse,
    FinalizedEvidence,
    QueryContract,
    ReaderAssessment,
    PremiseDisposition,
    PremiseReview,
    ResearchEvent,
    ResearchLimits,
    ResearchPlan,
    ResearchResult,
    RetrievalBatch,
    TemporalResolution,
    digest,
)
from .identity_join import ReviewedDayJoinReader
from .packing import token_estimate
from .requirement_graph import EvidenceRequirementGraph
from .temporal_join import DayJoinResolver


def evidence_records(bundles):
    """Bind request-local references to text AND provenance/version, not IDs alone."""
    records = {}
    for bundle in bundles:
        for value in (
            *bundle.current_state,
            *bundle.relevant_memories,
            *bundle.episodes,
            *bundle.procedures,
        ):
            key = (
                delivery_evidence_key(value)
                if hasattr(value, "metadata")
                else digest(asdict(value))
            )
            if key is None:
                raise ValueError("unbound_research_evidence")
            occurred_at = getattr(value, "occurred_at", None)
            occurred_at = occurred_at.isoformat() if occurred_at is not None else None
            key = digest((key, occurred_at))
            revision = getattr(value, "metadata", {}).get("source_revision")
            records[key] = EvidenceRecord(
                key,
                value.id,
                value.text,
                sha256(value.text.encode()).hexdigest(),
                revision,
                occurred_at,
            )
    return tuple(records.values())


class _TemporalSupportReplay:
    """Local memo of deterministic support only, never text or an authorization.

    The watch discards the entire attempt unless it receives a new guarded proof.
    All graph contracts have temporal requirements, so rendering never uses the
    original reader's free text. Recompute temporal values even on a hit.
    """

    def __init__(self, previous):
        self.previous = previous
        self.current = None

    @staticmethod
    def eligible(batch):
        bundle = batch.bundle
        return (not batch.partial_reason and not batch.receipts and not bundle.current_state
                and all(complete_source_metadata_matches(item) for item in (
                    *bundle.relevant_memories, *bundle.episodes, *bundle.procedures,
                )))

    def lookup(self, reader, binding):
        old, self.previous = self.previous, None
        if old is not None and old[0] is reader and old[1] == binding:
            return ReaderAssessment(supports=old[2])
        return None


def premise_review_digest(contract, assessment, records):
    """Bind the host contract, exact Reader proposal and ordered full read set."""
    return digest(("premise-review/1", contract.fingerprint, asdict(assessment),
                   tuple(asdict(r) for r in records)))


def _review_failure(error):
    """Do not log model output or untrusted exception strings."""
    from json import JSONDecodeError

    if isinstance(error, (JSONDecodeError, RecursionError)):
        return "json"
    if type(error) is not ValueError or len(error.args) != 1 or type(error.args[0]) is not str:
        return "adapter"
    code = error.args[0]
    if code in ("duplicate_reader_json_key", "nonfinite_reader_json"):
        return "json"
    if code in ("invalid_premise_json_fields", "invalid_premise_dispositions",
                "invalid_premise_disposition_fields"):
        return "schema"
    if code in ("invalid_premise_review_requirements", "duplicate_premise_disposition",
                "invalid_support_requirement"):
        return "requirement"
    if code in ("invalid_premise_review_witness", "unknown_request_local_reference",
                "duplicate_evidence_keys", "invalid_evidence_keys", "invalid_evidence_key"):
        return "citation"
    if code in ("invalid_premise_state", "invalid_premise_witnesses"):
        return "state_or_witness"
    if code in ("premise_full_input_budget_exceeded", "premise_prompt_exceeds_reservation"):
        return "input_limit"
    if code in ("premise_model_usage_mismatch", "complete_premise_model_reply_required",
                "premise_response_body_budget_exceeded"):
        return "receipt_or_output"
    return "adapter"

 
def _question_plan_failure(error):
    """Fixed diagnostic codes only; never expose planner output or error text."""
    from json import JSONDecodeError

    if isinstance(error, (JSONDecodeError, RecursionError)):
        return "json"
    if type(error) is not ValueError or len(error.args) != 1 or type(error.args[0]) is not str:
        return "adapter"
    return {
        "duplicate_reader_json_key": "json",
        "nonfinite_reader_json": "json",
        "invalid_question_plan": "schema",
        "invalid_question_plan_fields": "schema",
        "invalid_question_plan_role": "role",
        "invalid_question_plan_anchor": "anchor",
        "nonextractive_question_plan_anchor": "nonextractive",
        "duplicate_question_plan_anchor": "duplicate",
    }.get(error.args[0], "adapter")


class _Stop(Exception):
    pass


def _input_cost(inputs, overhead=0):
    if type(overhead) is not int or not 0 <= overhead <= 32768:
        raise _Stop("invalid_adapter_reservation")
    return (len(canonical_json(inputs).encode()) if inputs else 0) + overhead


def _reader_inputs(contract, records):
    return contract.reader_view(), tuple(asdict(r) for r in records)


class _Session:
    def __init__(self, contract, sink, invalidated=None):
        self.invalidated = invalidated
        self.contract, self.sink = contract, sink
        self.started = monotonic()
        self.calls = self.tokens = self.models = self.actual_models = 0
        self.unknown_usage = self.known_input = self.known_output = 0
        self.events = []
        self.attempt_id = uuid4().hex

    async def call(self, stage, invoke, *, inputs=(), output=0, models=0, final=False, overhead=0):
        # Host range changes can invalidate even unchanged rows. Stop before
        # starting another callback, including journals and the reader.
        if self.invalidated is not None and self.invalidated.is_set():
            raise _Stop("refresh_invalidated")
        limits = self.contract.limits
        remaining = limits.max_elapsed_ms - int((monotonic() - self.started) * 1000)
        if remaining <= 0:
            raise _Stop("deadline_exceeded")
        # A final revalidation slot is never spent on a reader or a planner.
        if self.calls >= limits.max_calls - (not final):
            raise _Stop("call_budget_exhausted")
        input_tokens = _input_cost(inputs, overhead)
        reserved = input_tokens + output
        if self.tokens + reserved > limits.max_reserved_tokens:
            raise _Stop("token_budget_exhausted")
        if self.models + models > limits.max_model_calls:
            raise _Stop("model_call_budget_exhausted")
        self.calls += 1
        self.tokens += reserved
        self.models += models
        allowance = CallAllowance(
            digest((self.contract.fingerprint, self.attempt_id, self.calls, stage)),
            input_tokens,
            output,
            models,
            remaining,
        )
        self.events.append(ResearchEvent(stage, "reserved", allowance.call_id, reserved))
        try:
            async with asyncio.timeout(remaining / 1000):
                result = await invoke(allowance)
        except TimeoutError as error:
            self.unknown_usage += models
            self.events.append(ResearchEvent(stage, "timed_out", allowance.call_id, reserved))
            raise _Stop("deadline_exceeded") from error
        except asyncio.CancelledError:
            self.events.append(ResearchEvent(stage, "cancelled", allowance.call_id, reserved))
            raise
        except Exception as error:
            self.unknown_usage += models
            if stage == "premise_review":
                self.events.append(ResearchEvent(
                    "review_rejection", _review_failure(error), allowance.call_id,
                ))
            self.events.append(ResearchEvent(stage, "failed", allowance.call_id, reserved))
            raise _Stop("callback_failed") from error
        if isinstance(result, (ReaderAssessment, PremiseReview, ResearchPlan, RetrievalBatch)):
            if result.model_calls > models:
                if stage == "reader" and models == 0:
                    # Preserve the callback's reported usage for diagnostics;
                    # a rejected over-budget call is not a successful answer.
                    self.actual_models += result.model_calls
                    self.unknown_usage += result.input_tokens is None or result.output_tokens is None
                    self.known_input += result.input_tokens or 0
                    self.known_output += result.output_tokens or 0
                raise _Stop("unbudgeted_model_call")
            if stage == "reader" and models == 0 and (result.input_tokens or result.output_tokens):
                raise _Stop("inconsistent_model_free_usage")
            self.actual_models += result.model_calls
            if result.model_calls:
                self.unknown_usage += result.input_tokens is None or result.output_tokens is None
                self.known_input += result.input_tokens or 0
                self.known_output += result.output_tokens or 0
                if result.output_tokens is not None and result.output_tokens > output:
                    raise _Stop("model_output_budget_exceeded")
                if result.input_tokens is not None and result.input_tokens > input_tokens:
                    raise _Stop("model_input_budget_exceeded")
        elif models:
            self.unknown_usage += models
        if isinstance(result, (ReaderAssessment, PremiseReview, ResearchPlan)):
            if len(canonical_json(asdict(result)).encode()) > max(512, output * 4):
                raise _Stop("response_body_budget_exceeded")
        self.events.append(ResearchEvent(stage, "completed", allowance.call_id, reserved))
        return result

    async def record(self, action, outcome, records=()):
        keys = tuple(record.key for record in records)
        self.events.append(ResearchEvent(action, outcome, evidence_keys=keys))
        if self.sink is None:
            return
        from ..operations.decision_records import PolicyDecisionRecord

        record = PolicyDecisionRecord(
            id=digest(
                (self.contract.fingerprint, self.attempt_id, len(self.events), action, outcome)
            ),
            scope=self.contract.query.scope,
            stage="retrieval",
            action="research_" + action,
            reasons=(outcome,),
            policy_version="evidence-research/1",
            input_versions=(self.contract.fingerprint,),
            evidence_references=keys,
            memory_ids=tuple(dict.fromkeys(r.source_id for r in records)),
            cost_references=tuple(e.call_id for e in self.events if e.outcome == "reserved"),
            outcome="proposed" if action == "delivery_candidate" else "applied",
        )
        await self.call("decision_journal", lambda _: self.sink(record))

    def result(
        self, status, reason, *, answer=None, records=(), receipts=(), missing=(), view=None, proof=None
    ):
        result_type = ResearchResult if proof is None else ProvenResearchResult
        return result_type(
            status=status,
            answer=answer,
            reason=reason,
            evidence=tuple(records),
            coverage_receipts=tuple(receipts),
            missing_requirements=tuple(missing),
            events=tuple(self.events),
            calls=self.calls,
            reserved_tokens=self.tokens,
            model_calls=self.actual_models,
            model_call_reservations=self.models,
            unknown_model_usage_calls=self.unknown_usage,
            known_input_tokens=self.known_input,
            known_output_tokens=self.known_output,
            view_response=view,
            **({"proof": proof} if proof is not None else {}),
        )


def _reserve_waves(
    contract, backend, *, planner=False, temporal_resolver=False, reader_model_calls=1,
    verify_day_join=False, journal=False,
):
    """Only open, current, native-only evidence acquisition is eligible.

    The host opt-in promises that its adapter respects smaller search queries.
    Never change census fingerprints, registered views, current-state delivery,
    historical coordinates or the exact-reader packing contract.
    """
    query, limits = contract.query, contract.limits
    temporal_calls = 2 if temporal_resolver and any(
        r.kind == "temporal" for r in contract.requirements
    ) else 0
    return (
        getattr(backend, "guard_reader_input", False) is True
        and getattr(backend, "reader_budget", None) is None
        and contract.registered_question is None
        and query.valid_at is None and query.known_at is None
        and not query.include_current_state
        and limits.max_rounds > 1
        # Each wave journals acquisition, then delivery journals the candidate.
        # Do not shrink the initial search if a second read cannot be delivered.
        and limits.max_calls >= (
            7 + 3 * int(journal) + 2 * int(planner) + temporal_calls + int(verify_day_join)
        )
        and limits.max_model_calls >= 2 * reader_model_calls + int(planner)
        and query.token_budget >= 128 and query.limit >= 2
        and limits.max_evidence_items >= 2
        and len(contract.requirements) > 1
        and all(r.kind in ("fact", "temporal") and r.allowed_routes == ("native",)
                for r in contract.requirements)
    )


def _wave_contract(contract, records, *, initial, searches_left):
    """Bound each search by residual *unique-evidence* budget.

    Reserve half for a follow-up on the first wave; divide residual capacity
    among remaining gaps in a later wave. The MemoryQuery floor is 64.
    The outer contract remains authoritative for the reader and final guard.
    """
    tokens = contract.query.token_budget - sum(token_estimate(r.text) for r in records)
    items = contract.limits.max_evidence_items - len(records)
    if tokens < 64 or items < 1:
        return None
    divisor = 2 if initial else searches_left
    return replace(contract, query=replace(
        contract.query,
        token_budget=min(tokens, max(64, tokens // divisor)),
        limit=min(contract.query.limit, items, max(1, items // divisor)),
    ))


def _can_recover_wave(session, records, round_index, *, reader_model_calls=1):
    """Admission for one append-only retry of the original open fact query.

    These are lower bounds on work still required, not a promise that a
    reader of the expanded evidence will fit the transport/time budget.
    Session.call and the normal aggregate and delivery guards remain binding.
    """
    contract = session.contract
    limits = contract.limits
    # Search + input guard + reader + final guard, and two optional journal
    # calls. No new planner/temporal call is needed for a successful fact retry.
    minimum_calls = 4 + 2 * int(session.sink is not None)
    minimum_transport = (
        len(canonical_json((contract.fingerprint, contract.query.text)).encode())
        + contract.query.token_budget + limits.reader_output_tokens
    )
    return (
        all(req.kind == "fact" for req in contract.requirements)
        and round_index + 1 < limits.max_rounds
        and session.calls + minimum_calls <= limits.max_calls
        and session.models + reader_model_calls <= limits.max_model_calls
        and session.tokens + minimum_transport <= limits.max_reserved_tokens
        and len(records) < limits.max_evidence_items
        and sum(token_estimate(r.text) for r in records) < contract.query.token_budget
    )


class EvidenceResearchLoop:
    """A host-owned query, one initial recall, then at most N bounded waves.

    ``backend.search`` returns RetrievalBatch, ``backend.finalize`` returns
    FinalizedEvidence. ``reader`` and optional ``planner`` are async callables
    accepting the contract, immutable record tuple and CallAllowance. A temporal
    resolver is trusted typed extraction; it does not call a language model.
    The trusted host may explicitly set reader_model_calls=0 for a local,
    deterministic reader that enforces the zero-model CallAllowance. This is
    not a sandbox or a token/currency waiver. Planner and retrieval model
    reservations, input/final guards and transport limits remain binding.
    Opt-in reader_accepts_finalized_evidence is for a trusted zero-model host
    adapter only. It receives a detached, request-local FinalizedEvidence via
    a keyword argument after the same native input guard. It is not a reusable
    authorization, model payload or proof-replay input. The final guard remains
    mandatory. No extra search or guard call is introduced.
    For compiled calendar joins, a separate day_join_verifier can bind the
    operands and check the proposed result against the host's own witnesses.
    """

    def __init__(
        self,
        backend,
        reader,
        *,
        planner=None,
        temporal_resolver=None,
        view=None,
        decision_sink=None,
        reserve_research_budget=False,
        allow_unavailable_route_fallback=False,
        reader_model_calls=1,
        requirement_graph=None,
        proof_context_sha256=None,
        day_join_verifier=None,
        identity_reader=None,
        reader_accepts_finalized_evidence=False,
        premise_verifier=None,
    ):
        # A wrapped resolver must explicitly identify the independent review.
        # Never let a missing binding downgrade a reviewed query to plain recall.
        if (isinstance(temporal_resolver, MethodType)
                and temporal_resolver.__func__ is ReviewedDayJoinReader.resolve):
            owner = temporal_resolver.__self__
            if identity_reader is not None and owner is not identity_reader:
                raise ValueError("identity_reader_mismatch")
            identity_reader = owner
        if identity_reader is not None and type(identity_reader) is not ReviewedDayJoinReader:
            raise ValueError("typed_identity_reader_required")
        self.identity_reader = identity_reader
        if day_join_verifier is not None and (
            type(day_join_verifier) is not DayJoinResolver or temporal_resolver is None
        ):
            raise ValueError("day_join_verifier_requires_resolver_and_host_plan")
        self.day_join_verifier = day_join_verifier
        if requirement_graph is not None and (
            type(requirement_graph) is not EvidenceRequirementGraph or planner is not None
        ):
            raise ValueError("host_requirement_graph_requires_no_external_planner")
        if proof_context_sha256 is not None:
            validate_proof_digest(proof_context_sha256)
            if (requirement_graph is None or type(reader_model_calls) is not int
                    or reader_model_calls != 0):
                raise ValueError("proof_requires_deterministic_requirement_graph")
        self.proof_context_sha256 = proof_context_sha256
        self.requirement_graph = requirement_graph
        if type(reserve_research_budget) is not bool:
            raise ValueError("invalid_reserve_research_budget")
        if type(allow_unavailable_route_fallback) is not bool:
            raise ValueError("invalid_unavailable_route_fallback")
        if type(reader_model_calls) is not int or reader_model_calls not in (0, 1):
            raise ValueError("invalid_reader_model_calls")
        if (reader_model_calls == 0
                and getattr(backend, "guard_reader_input", False) is not True):
            raise ValueError("deterministic_reader_requires_input_guard")
        if type(reader_accepts_finalized_evidence) is not bool:
            raise ValueError("invalid_reader_finalized_evidence_option")
        if reader_accepts_finalized_evidence and (
            reader_model_calls != 0 or proof_context_sha256 is not None
        ):
            raise ValueError("finalized_evidence_reader_requires_zero_model_without_proof_replay")
        self._reader_accepts_finalized_evidence = reader_accepts_finalized_evidence
        if premise_verifier is not None and (
            not callable(premise_verifier)
            or premise_verifier is reader
            or getattr(backend, "guard_reader_input", False) is not True
            or requirement_graph is not None
            or reserve_research_budget
            or self.identity_reader is not None
        ):
            raise ValueError("premise_verifier_requires_independent_guarded_open_research")
        self.premise_verifier = premise_verifier
        self._reader_model_calls = reader_model_calls
        self.reserve_research_budget = reserve_research_budget
        self.allow_unavailable_route_fallback = allow_unavailable_route_fallback
        self.backend, self.reader, self.planner = backend, reader, planner
        self.temporal_resolver, self.view, self.decision_sink = (
            temporal_resolver,
            view,
            decision_sink,
        )

    async def answer(
        self, contract: QueryContract, *, _invalidated=None, _temporal_support=None,
        question_planner=None,
    ) -> ResearchResult:
        if type(contract) is not QueryContract:
            raise TypeError("host_query_contract_required")
        contract = deepcopy(contract)
        if self.premise_verifier is not None and (
            contract.registered_question is not None
            or contract.identity_review_sha256 is not None
            or any(r.kind not in ("fact", "temporal") or "census" in r.allowed_routes
                   for r in contract.requirements)
        ):
            raise ValueError("premise_verifier_requires_open_requirements")
        verifier = self.day_join_verifier
        if verifier is not None and verifier.plan.contract.fingerprint != contract.fingerprint:
            raise ValueError("day_join_verifier_contract_mismatch")
        graph = self.requirement_graph
        proof_context = self.proof_context_sha256
        processed_refs = {}
        reader_input_digests = []
        if graph is not None:
            graph.validate_contract(contract)
        if (
            hasattr(self.backend, "bound_scope")
            and contract.query.scope != self.backend.bound_scope
        ):
            raise ValueError("research_scope_outside_memory")
        reader_model_calls = self._reader_model_calls
        if (reader_model_calls == 0
                and getattr(self.backend, "guard_reader_input", False) is not True):
            raise ValueError("deterministic_reader_requires_input_guard")
        session = _Session(contract, self.decision_sink, _invalidated)
        if graph is not None:
            session.events.append(ResearchEvent("requirement_graph", graph.fingerprint))
        if reader_model_calls == 0:
            session.events.append(ResearchEvent("reader_model_budget", "host_declared_zero"))
        bundles, receipts, records = [], [], ()
        requirements = {r.id: r for r in contract.requirements}
        missing = tuple(requirements)
        try:
            final_guard = getattr(self.backend, "finalize", None)
            guard_options = {}
            if contract.identity_review_sha256 is not None or self.identity_reader is not None:
                reader = self.identity_reader
                final_guard = getattr(self.backend, "finalize_reviewed", None)
                if (reader is None or not callable(final_guard)
                        or getattr(self.backend, "guard_reader_input", False) is not True):
                    raise _Stop("identity_guard_unavailable")
                if reader.reviewed.plan.contract.fingerprint != contract.fingerprint:
                    raise _Stop("identity_guard_mismatch")
                guard_options = {
                    "reviewed": reader.reviewed, "catalog": reader.catalog, "store": reader.store,
                }

            require_census = getattr(self.backend, "requires_census_route", None)
            restricted = (
                (callable(require_census) and require_census(contract))
                or any(r.allowed_routes == ("census",) for r in contract.requirements)
            )
            if restricted and (
                len(contract.requirements) != 1 or contract.registered_question is not None
                or contract.requirements[0].allowed_routes != ("census",)
                or contract.requirements[0].kind not in ("enumeration", "absence")
            ):
                raise _Stop("restricted_census_contract_required")
            historical = contract.query.valid_at is not None or contract.query.known_at is not None
            if contract.registered_question is not None:
                if self.view is None:
                    return session.result("partial", "registered_view_unavailable", missing=missing)
                if historical and getattr(self.view, "supports_history", False) is not True:
                    raise _Stop("historical_view_unsupported")
                # Registered questions never fall through to weaker general recall.
                response = await session.call(
                    "registered_view", lambda a: self._read_view(contract, a)
                )
                return session.result(
                    "view" if response.get("availability_status") == "valid" else "partial",
                    "registered_view",
                    view=response,
                    missing=missing,
                )
            if historical and getattr(self.backend, "supports_history", False) is not True:
                return session.result("partial", "historical_research_unsupported", missing=missing)

            if question_planner is not None:
                from .evidence_research_reader import BoundedJsonQuestionPlanner

                if (type(question_planner) is not BoundedJsonQuestionPlanner
                        or self.premise_verifier is None or self.planner is not None
                        or restricted or graph is not None or verifier is not None
                        or contract.requirements != (EvidenceRequirement("fact", contract.query.text),)):
                    raise _Stop("question_planner_requires_reviewed_single_fact")
                limits = contract.limits
                if limits.max_model_calls < 2 + reader_model_calls:
                    raise _Stop("model_call_budget_exhausted")
                if limits.max_calls < 7:  # plan, search, two guarded calls and final check
                    raise _Stop("call_budget_exhausted")
                question = contract.query.text
                plan = await session.call(
                    "question_plan",
                    lambda a: question_planner(question, contract.query.token_budget, a),
                    inputs=({"question": question},), models=1,
                    output=limits.reader_output_tokens, overhead=question_planner.input_overhead_bytes,
                )
                try:
                    extra = question_planner.requirements(question, plan.answer)
                except (ValueError, RecursionError) as error:
                    session.events.append(ResearchEvent(
                        "question_plan_rejection", _question_plan_failure(error),
                    ))
                    raise _Stop("invalid_question_plan") from error
                handles = getattr(getattr(self.backend, "kernel", None), "handles_fact_question", None)
                if callable(handles) and any(handles(r.search_text) for r in extra):
                    raise _Stop("use_configured_question_route")
                # Only append bounded, extractive search obligations. The full
                # question remains mandatory and the same accounting session
                # pays for planning, every follow-up, review and delivery.
                contract = replace(contract, requirements=contract.requirements + extra)
                session.contract = contract
                requirements = {r.id: r for r in contract.requirements}
                missing = tuple(requirements)
                session.events.append(ResearchEvent("question_plan_size", str(len(extra))))

            budgeted = self.reserve_research_budget and _reserve_waves(
                contract, self.backend, planner=self.planner is not None,
                temporal_resolver=self.temporal_resolver is not None,
                reader_model_calls=reader_model_calls, verify_day_join=verifier is not None,
                journal=session.sink is not None,
            )
            if self.reserve_research_budget:
                session.events.append(ResearchEvent(
                    "wave_budget", "enabled" if budgeted else "ineligible_legacy"
                ))
            # Bounded censuses must not leak unconstrained first-wave text to
            # either a reader or a decision sink. Never widen on a missing row.
            pending = (
                (EvidenceGap(contract.requirements[0].id, "census"),)
                if restricted else (None,)
            )
            attempted = set()
            recovery_used = False
            recovery_pending = False
            unavailable = set()

            def unavailable_native_gap(round_index):
                # Only a still-missing, explicitly unavailable semantic route
                # is eligible. Schedule one at a time: its evidence may also
                # satisfy other obligations, so reassess before spending more.
                if not unavailable or not _can_recover_wave(
                    session, records, round_index, reader_model_calls=reader_model_calls
                ):
                    return None
                for rid in missing:
                    if rid not in unavailable or (rid, "native") in attempted:
                        continue
                    requirement = requirements[rid]
                    floor = (_input_cost((contract.fingerprint, requirement.search_text))
                             + contract.query.token_budget
                             + _input_cost(_reader_inputs(contract, records),
                                           getattr(self.reader, "input_overhead_bytes", 0))
                             + contract.limits.reader_output_tokens)
                    if session.tokens + floor <= contract.limits.max_reserved_tokens:
                        session.events.append(ResearchEvent(
                            "route_fallback", "semantic_unavailable_to_native"
                        ))
                        return EvidenceGap(rid, "native")
                return None

            for round_index in range(contract.limits.max_rounds):
                recovering = recovery_pending
                recovery_pending = False
                before = {r.key for r in records}
                before_receipts = {r.signature for r in receipts}
                if budgeted and round_index:
                    # A single search can satisfy multiple leaves. Do not spend
                    # the reader's input guard, reader and final guard on a
                    # redundant search. Include both journals and host checks.
                    tail = 3 + 2 * int(session.sink is not None)
                    tail += int(self.temporal_resolver is not None and any(
                        r.kind == "temporal" for r in contract.requirements
                    )) + int(verifier is not None)
                    slots = contract.limits.max_calls - session.calls - tail
                    if slots < 1:
                        raise _Stop("call_budget_exhausted")
                    if session.models + reader_model_calls > contract.limits.max_model_calls:
                        raise _Stop("model_call_budget_exhausted")
                    if len(pending) > slots:
                        session.events.append(ResearchEvent("wave_budget", "reserved_for_validation"))
                        pending = pending[:slots]
                for gap_index, gap in enumerate(pending):
                    requirement = requirements[gap.requirement_id] if gap else None
                    route = gap.route if gap else "native"
                    search_contract = contract
                    if budgeted and recovering:
                        # Use the original query and full original cap exactly
                        # once. The unique union must still fit the global cap;
                        # never drop previously observed inputs to make room.
                        session.events.append(ResearchEvent(
                            "wave_recovery", "original_query_full_cap"
                        ))
                    elif budgeted:
                        search_contract = _wave_contract(
                            contract, records, initial=round_index == 0,
                            searches_left=len(pending) - gap_index,
                        )
                        if search_contract is None:
                            session.events.append(ResearchEvent(
                                "wave_budget", "context_capacity_exhausted"
                            ))
                            # Fresh evidence may already support the other gaps.
                            # Assess it before ending; do not mark unrun routes tried.
                            if before != {r.key for r in records}:
                                break
                            raise _Stop("evidence_budget_exhausted")
                        session.events.append(ResearchEvent(
                            "wave_budget",
                            f"tokens={search_contract.query.token_budget};items={search_contract.query.limit}",
                        ))
                    search_inputs = (
                        search_contract.fingerprint,
                        requirement.search_text if requirement else contract.query.text,
                    )
                    if budgeted and gap_index and before != {r.key for r in records}:
                        # A new search cannot shrink the append-only reader input.
                        # Preserve the existing packet when even this lower bound
                        # would no longer fit. The actual call is checked again.
                        floor = _input_cost(
                            _reader_inputs(contract, records),
                            getattr(self.reader, "input_overhead_bytes", 0),
                        ) + contract.limits.reader_output_tokens
                        extra = _input_cost(search_inputs) + search_contract.query.token_budget
                        if session.tokens + extra + floor > contract.limits.max_reserved_tokens:
                            session.events.append(ResearchEvent(
                                "wave_budget", "reserved_for_validation"
                            ))
                            break
                    batch = await session.call(
                        "retrieve_" + route,
                        lambda a, r=requirement, p=route, c=search_contract: self.backend.search(
                            c,
                            r,
                            p,
                            a,
                        ),
                        inputs=search_inputs,
                        output=search_contract.query.token_budget,
                        models=1
                        if route == "semantic" and getattr(self.backend, "semantic_model_calls", 0)
                        else 0,
                    )
                    if type(batch) is not RetrievalBatch or type(batch.bundle) is not MemoryBundle:
                        raise _Stop("invalid_retrieval_batch")
                    if type(batch.receipts) is not tuple or len(batch.receipts) > 1:
                        raise _Stop("invalid_coverage_receipts")
                    if budgeted:
                        # A search-local fingerprint cannot authorize closed coverage.
                        if batch.receipts:
                            raise _Stop("unexpected_wave_coverage_receipt")
                        local = evidence_records((batch.bundle,))
                        if (len(local) > search_contract.query.limit
                                or sum(token_estimate(r.text) for r in local)
                                > search_contract.query.token_budget):
                            raise _Stop("bounded_search_contract_exceeded")
                    if batch.partial_reason:
                        session.events.append(
                            ResearchEvent("retrieve_" + route, batch.partial_reason)
                        )
                    # A closed pair must not fall through to open acquisition or
                    # disclose one operand when the other could not be certified.
                    if (batch.partial_reason
                            and getattr(self.backend, "require_complete_retrieval", False) is True):
                        raise _Stop(batch.partial_reason)
                    if restricted and (batch.partial_reason or not batch.receipts):
                        raise _Stop("restricted_census_unavailable")
                    fresh = evidence_records((*bundles, batch.bundle))
                    # An unavailable backend is not evidence of absence.
                    # Record only an actual, non-progressing failure for a
                    # host-authorized open fact. Another gap may have made
                    # progress in this wave; retain the failure until reassessment.
                    if (self.allow_unavailable_route_fallback and not restricted
                            and not historical and graph is None and self.planner is None
                            and verifier is None and self.identity_reader is None
                            and getattr(self.backend, "guard_reader_input", False) is True
                            and all(r.kind == "fact" for r in requirements.values())
                            and gap is not None and route == "semantic"
                            and batch.partial_reason == "semantic_backend_unavailable"
                            and not batch.receipts
                            and {r.key for r in fresh} == {r.key for r in records}
                            and "native" in requirement.allowed_routes
                            and (requirement.id, "native") not in attempted):
                        unavailable.add(requirement.id)
                    if (
                        len(fresh) > contract.limits.max_evidence_items
                        or sum(token_estimate(r.text) for r in fresh) > contract.query.token_budget
                    ):
                        # Never trim a complete census and keep its complete receipt.
                        raise _Stop("evidence_budget_exhausted")
                    bundles.append(deepcopy(batch.bundle))
                    for receipt in batch.receipts:
                        if (
                            type(receipt) is not CoverageReceipt
                            or requirement is None
                            or receipt.requirement_id != requirement.id
                            or receipt.contract_fingerprint != contract.fingerprint
                            or receipt.domain != requirement.coverage_domain
                        ):
                            raise _Stop("invalid_coverage_binding")
                    receipts.extend(deepcopy(batch.receipts))
                    records = fresh
                    if gap:
                        attempted.add((gap.requirement_id, gap.route))
                if (
                    round_index
                    and before == {r.key for r in records}
                    and before_receipts == {r.signature for r in receipts}
                ):
                    fallback = unavailable_native_gap(round_index)
                    if fallback is not None:
                        pending = (fallback,)
                        continue
                    if budgeted and not recovery_used and _can_recover_wave(
                        session, records, round_index, reader_model_calls=reader_model_calls
                    ):
                        recovery_used = True
                        recovery_pending = True
                        pending = (None,)
                        session.events.append(ResearchEvent(
                            "wave_recovery", "scheduled_after_no_progress"
                        ))
                        continue
                    raise _Stop("no_new_evidence")
                await session.record("evidence", "acquired", records)
                checked_input = await self._guard_model_input(
                    session, "reader", records, bundles, receipts,
                    finalize=final_guard, guard_options=guard_options,
                    required=reader_model_calls == 0,
                )
                # Every wave presents cumulative inputs. A reader can use even
                # uncited text, independently of whether it emits a proof.
                try:
                    current_refs = dict(record_refs(records))
                    if any(current_refs.get(k) != v for k, v in processed_refs.items()):
                        raise ValueError("processing_record_changed")
                    processed_refs = current_refs
                    if proof_context is not None:
                        reader_input_digests.append(input_digest(records))
                except ValueError as error:
                    raise _Stop("invalid_processing_lineage") from error
                # Match every input (including uncited records and their order)
                # only after a fresh native search and its current input guard.
                binding = assessment = None
                reader = self.reader
                if (type(_temporal_support) is _TemporalSupportReplay
                        and not round_index and graph is not None and proof_context is not None
                        and not reader_model_calls and not historical and not guard_options
                        and not contract.query.include_current_state
                        and records and _temporal_support.eligible(batch)):
                    binding = (graph.fingerprint, proof_context, reader_input_digests[0])
                    assessment = _temporal_support.lookup(reader, binding)
                if assessment is None:
                    reader_kwargs = {}
                    if self._reader_accepts_finalized_evidence:
                        if type(checked_input) is not FinalizedEvidence:
                            raise _Stop("finalized_evidence_reader_requires_input_guard")
                        reader_kwargs["finalized_evidence"] = deepcopy(checked_input)
                    assessment = await session.call(
                        "reader",
                        lambda a, records=records: reader(
                            deepcopy(contract), deepcopy(records), a, **reader_kwargs
                        ),
                        inputs=_reader_inputs(contract, records),
                        output=contract.limits.reader_output_tokens,
                        models=reader_model_calls,
                        overhead=getattr(reader, "input_overhead_bytes", 0),
                    )
                else:
                    session.events.append(ResearchEvent("reader", "support_replayed"))
                if type(assessment) is not ReaderAssessment:
                    raise _Stop("invalid_reader_assessment")
                support = self._support(assessment, requirements, records)
                if self.premise_verifier is not None:
                    await self._guard_model_input(
                        session, "premise_review", records, bundles, receipts,
                        finalize=final_guard, guard_options=guard_options, required=True,
                    )
                    expected_review = premise_review_digest(contract, assessment, records)
                    review = await session.call(
                        "premise_review",
                        lambda a: self.premise_verifier(
                            deepcopy(contract), deepcopy(assessment), deepcopy(records), a
                        ),
                        inputs=(contract.reader_view(), asdict(assessment),
                                tuple(asdict(r) for r in records)),
                        output=contract.limits.reader_output_tokens, models=1,
                        overhead=getattr(self.premise_verifier, "input_overhead_bytes", 0),
                    )
                    assessment, support = self._apply_premise_review(
                        session, assessment, support, requirements, records,
                        review, expected_review,
                    )
                if graph is not None:
                    support = graph.ready_support(contract, support)
                temporal = await self._resolve_temporal(session, requirements, records, support)
                receipt_ids = {r.requirement_id for r in receipts}
                missing = tuple(
                    r.id
                    for r in contract.requirements
                    if r.id not in support
                    or r.kind in ("enumeration", "absence")
                    and r.id not in receipt_ids
                    or r.kind == "temporal"
                    and r.id not in temporal
                )
                if graph is not None:
                    missing = graph.propagate_missing(contract, missing, support, temporal)
                if not missing:
                    if verifier is not None:
                        verified = await session.call(
                            "day_join_verification",
                            lambda a: verifier.verify(
                                deepcopy(contract), deepcopy(records), support, temporal, a
                            ),
                        )
                        if verified is not True:
                            raise _Stop("day_join_verification_failed")
                    await session.record(
                        "delivery_candidate", "ready_for_final_validation", records
                    )
                    finalized = await session.call(
                        "final_guard",
                        lambda a: final_guard(
                            contract, tuple(bundles), tuple(receipts), a, **guard_options
                        ),
                        final=True,
                    )
                    # No model, journal or other external await after this boundary.
                    if guard_options and finalized is None:
                        raise _Stop("identity_changed_before_delivery")
                    if type(finalized) is not FinalizedEvidence:
                        raise _Stop("invalid_final_guard")
                    if (
                        type(finalized.bundles) is not tuple
                        or len(finalized.bundles) > len(bundles)
                        or type(finalized.valid_receipts) is not tuple
                        or len(finalized.valid_receipts) > len(receipts)
                    ):
                        raise _Stop("unbounded_final_guard")
                    final_records = evidence_records(finalized.bundles)
                    final_keys = {r.key for r in final_records}
                    if not final_keys <= {r.key for r in records}:
                        raise _Stop("final_guard_injected_evidence")
                    if not all(set(keys) <= final_keys for keys in support.values()):
                        return session.result(
                            "partial",
                            "evidence_changed_before_delivery",
                            missing=tuple(requirements),
                        )
                    valid = {r.requirement_id: r for r in finalized.valid_receipts if r in receipts}
                    if any(
                        r.kind in ("enumeration", "absence") and r.id not in valid
                        for r in contract.requirements
                    ):
                        return session.result(
                            "partial",
                            "coverage_changed_before_delivery",
                            missing=tuple(requirements),
                        )
                    for req in contract.requirements:
                        if req.id in valid and (
                            not set(valid[req.id].evidence_keys) <= final_keys
                            or req.kind == "absence"
                            and valid[req.id].source_versions
                        ):
                            return session.result(
                                "partial", "closed_world_condition_unsatisfied", missing=(req.id,)
                            )
                    try:
                        final_refs = dict(record_refs(final_records))
                    except ValueError as error:
                        raise _Stop("processing_evidence_changed_before_delivery") from error
                    if final_refs != processed_refs:
                        return session.result(
                            "partial",
                            "processing_evidence_changed_before_delivery",
                            missing=tuple(requirements),
                        )
                    answer = self._render(contract, assessment, temporal, valid)
                    if not answer.strip():
                        raise _Stop("empty_answer")
                    proof = None
                    if proof_context is not None:
                        try:
                            proof = build_research_proof(
                                contract, graph, proof_context, answer=answer, records=final_records,
                                support=support, temporal=temporal, reader_input_digests=reader_input_digests,
                                attempt_id=session.attempt_id, guard_call_id=session.events[-1].call_id,
                            )
                        except ValueError as error:
                            raise _Stop("invalid_delivery_proof") from error
                    if binding is not None and proof is not None:
                        # Detach even the support tuples from the reader proposal.
                        uses = tuple(EvidenceUse(n.requirement_id, n.evidence_keys)
                                     for n in proof.content.nodes)
                        _temporal_support.current = (reader, binding, uses)
                    session.events.append(
                        ResearchEvent(
                            "delivery", "validated", evidence_keys=tuple(sorted(final_keys))
                        )
                    )
                    return session.result(
                        "answered",
                        "supported_by_delivered_evidence",
                        answer=answer,
                        records=final_records,
                        receipts=tuple(valid.values()),
                        proof=proof,
                    )
                if restricted:
                    raise _Stop("restricted_census_incomplete")
                if round_index + 1 == contract.limits.max_rounds:
                    raise _Stop("round_budget_exhausted")
                gaps = assessment.gaps
                if graph is not None:
                    # Validate any reader proposal but use the host graph's
                    # bounded searchable frontier rather than query derived nodes.
                    self._gaps(gaps, requirements, missing)
                    pending = graph.next_gaps(contract, missing, attempted)
                    if not pending:
                        raise _Stop("dependency_frontier_exhausted")
                    continue
                if self.planner is not None:
                    await self._guard_model_input(
                        session, "planner", records, bundles, receipts,
                        finalize=final_guard, guard_options=guard_options,
                    )
                    plan = await session.call(
                        "planner",
                        lambda a, assessment=assessment, records=records: self.planner(
                            deepcopy(contract), deepcopy(assessment), deepcopy(records), a
                        ),
                        inputs=(
                            contract.payload(),
                            asdict(assessment),
                            tuple(asdict(r) for r in records),
                        ),
                        output=contract.limits.reader_output_tokens,
                        models=1,
                        overhead=getattr(self.planner, "input_overhead_bytes", 0),
                    )
                    if type(plan) is not ResearchPlan:
                        raise _Stop("invalid_research_plan")
                    gaps = plan.gaps
                if not gaps:
                    gaps = tuple(
                        EvidenceGap(
                            rid,
                            "census"
                            if requirements[rid].kind in ("enumeration", "absence")
                            else requirements[rid].allowed_routes[0],
                        )
                        for rid in missing
                    )
                self._gaps(gaps, requirements, missing)
                pending = tuple(g for g in gaps if (g.requirement_id, g.route) not in attempted)
                if not pending:
                    fallback = unavailable_native_gap(round_index)
                    if fallback is None:
                        raise _Stop("no_untried_search")
                    pending = (fallback,)
                if self.premise_verifier is not None:
                    # A new search is useful only if another guarded read and
                    # independent review can still reach a final check.
                    limits = contract.limits
                    if session.models + reader_model_calls + 1 > limits.max_model_calls:
                        raise _Stop("model_call_budget_exhausted")
                    slots = limits.max_calls - session.calls - 5
                    if verifier is not None:
                        slots -= 2  # temporal resolution and host recomputation
                    if slots < 1:
                        raise _Stop("call_budget_exhausted")
                    pending = pending[:slots]
            raise _Stop("round_budget_exhausted")
        except _Stop as stop:
            session.events.append(ResearchEvent("stop", str(stop)))
            # Retained evidence is diagnostic only and is not redelivered after
            # an interrupted run, because it has not passed the final boundary.
            return session.result("partial", str(stop), missing=missing)

    async def _read_view(self, contract, allowance):
        gate = getattr(self.backend, "serving_access", None)
        if gate is None:
            return await self.view.read(contract, allowance)
        async with gate(contract.query.scope):
            return await self.view.read(contract, allowance)

    async def _guard_model_input(
        self, session, stage, records, bundles, receipts, *, finalize, guard_options, required=False
    ):
        enabled = getattr(self.backend, "guard_reader_input", False)
        if required and enabled is not True:
            raise _Stop("deterministic_reader_requires_input_guard")
        if not enabled:
            return
        checked = await session.call(
            stage + "_input_guard",
            lambda a: finalize(
                session.contract, tuple(bundles), tuple(receipts), a, **guard_options
            ),
        )
        if guard_options and checked is None:
            raise _Stop("identity_changed_before_" + stage)
        if type(checked) is not FinalizedEvidence:
            raise _Stop("invalid_" + stage + "_input_guard")
        if (evidence_records(checked.bundles) != records
                or checked.valid_receipts != tuple(receipts)):
            raise _Stop("evidence_changed_before_" + stage)
        return checked

    async def _resolve_temporal(self, session, requirements, records, support):
        contract = session.contract
        needed = tuple(r for r in contract.requirements if r.kind == "temporal" and r.id in support)
        if not needed or self.temporal_resolver is None:
            return {}
        values = await session.call(
            "temporal_policy",
            lambda allowance: self.temporal_resolver(
                deepcopy(contract), deepcopy(records), allowance
            ),
        )
        if type(values) is not tuple or len(values) > len(needed):
            raise _Stop("invalid_temporal_policy")
        temporal = {}
        for value in values:
            if type(value) is not TemporalResolution or value.requirement_id in temporal:
                raise _Stop("invalid_temporal_policy")
            req = requirements.get(value.requirement_id)
            if (
                req is None
                or req.kind != "temporal"
                or value.precision != req.precision
                or value.approximate
                and not contract.allow_approximate
                or not set(value.evidence_keys) <= set(support.get(req.id, ()))
            ):
                raise _Stop("precision_policy_mismatch")
            temporal[req.id] = value
        return temporal

    @staticmethod
    def _apply_premise_review(session, assessment, support, requirements, records,
                              review, expected_digest):
        if (type(review) is not PremiseReview or review.input_sha256 != expected_digest
                or {r.requirement_id for r in review.dispositions} != set(requirements)):
            raise _Stop("invalid_premise_review_binding")
        available = {r.key for r in records}
        for row in review.dispositions:
            if not set(row.evidence_keys) <= available:
                raise _Stop("invalid_premise_review_witness")
        # A second adapter can veto, but cannot create or rewrite an answer,
        # promote an unclaimed premise, or replace its Reader citations.
        accepted = {}
        for row in review.dispositions:
            rid = row.requirement_id
            agreed = (row.state == "supported" and rid in support
                      and set(support[rid]) == set(row.evidence_keys))
            if agreed:
                accepted[rid] = support[rid]
            elif row.state == "supported":
                session.events.append(ResearchEvent(
                    "premise_review_disagreement",
                    "citation_set_mismatch" if rid in support else "reader_missing",
                ))
            outcome = row.state if row.state != "supported" or agreed else "unconfirmed"
            session.events.append(ResearchEvent("premise_review_state", rid + ":" + outcome,
                                                evidence_keys=row.evidence_keys))
        # The Reader may omit a gap or specify only a subset. Schedule from
        # the complete reviewed state, preserving only host-approved routes.
        priority = {"refuted": 0, "conflict": 0, "missing": 1, "unknown": 2, "supported": 3}
        states = {row.requirement_id: row.state for row in review.dispositions}
        gaps = ()
        for rid in sorted(requirements, key=lambda r: priority[states[r]]):
            if rid not in accepted:
                proposed = tuple(g for g in assessment.gaps if g.requirement_id == rid)
                gaps += proposed or (EvidenceGap(rid, requirements[rid].allowed_routes[0]),)
        if len(gaps) > 16:
            raise _Stop("premise_review_gap_budget_exceeded")
        return replace(assessment,
                       supports=tuple(u for u in assessment.supports
                                      if u.requirement_id in accepted),
                       gaps=gaps), accepted

    @staticmethod
    def _support(assessment, requirements, records):
        keys, support = {r.key for r in records}, {}
        for use in assessment.supports:
            if (
                use.requirement_id not in requirements
                or use.requirement_id in support
                or not set(use.evidence_keys) <= keys
            ):
                raise _Stop("invalid_reader_support")
            req = requirements[use.requirement_id]
            if not use.evidence_keys and req.kind not in ("enumeration", "absence"):
                raise _Stop("uncited_reader_support")
            support[use.requirement_id] = use.evidence_keys
        EvidenceResearchLoop._gaps(assessment.gaps, requirements, tuple(requirements))
        if any(gap.requirement_id in support for gap in assessment.gaps):
            raise _Stop("contradictory_reader_assessment")
        return support

    @staticmethod
    def _gaps(gaps, requirements, missing):
        if type(gaps) is not tuple or len(gaps) > 16:
            raise _Stop("invalid_gap_plan")
        seen = set()
        for gap in gaps:
            if (
                type(gap) is not EvidenceGap
                or gap.requirement_id not in missing
                or gap.requirement_id not in requirements
                or gap.route not in requirements[gap.requirement_id].allowed_routes
                or (gap.requirement_id, gap.route) in seen
            ):
                raise _Stop("invalid_gap_plan")
            seen.add((gap.requirement_id, gap.route))

    @staticmethod
    def _render(contract, assessment, temporal, receipts):
        # Closed counts and time values are never copied from the reader's prose.
        if all(r.kind == "fact" for r in contract.requirements):
            return assessment.answer
        values = []
        for req in contract.requirements:
            if req.kind in ("enumeration", "absence"):
                value = count_text(req, len(receipts[req.id].source_versions))
            elif req.kind == "temporal":
                result = temporal[req.id]
                value = ("Approximately: " if result.approximate else "") + result.value
            else:
                # Freeform fact prose cannot silently smuggle a different
                # complete count or a finer time claim into mixed output.
                value = "Supported by the cited evidence."
            values.append(req.id + ": " + value)
        return "\n".join(values)


__all__ = [
    "EvidenceResearchLoop",
    "QueryContract",
    "EvidenceRequirement",
    "EvidenceGap",
    "EvidenceUse",
    "ReaderAssessment",
    "PremiseDisposition",
    "PremiseReview",
    "premise_review_digest",
    "ResearchPlan",
    "ResearchLimits",
    "ResearchResult",
    "CoverageReceipt",
    "TemporalResolution",
    "CallAllowance",
    "evidence_records",
]
