"""Opt-in, request-scoped execution of ModelRouter bindings.

Bind once, then pass the returned port to AgentMemory, ExtractionPolicy or
EvidenceResearchLoop. Each invocation is independently authorized. The host's
local counter must include templates and any extra context. The trusted host
also verifies the actual deployment and transport settings at authorization:
ports without usage fields cannot enforce provider billing, reasoning switches
or output caps themselves. No implicit retry or endpoint fallback.
"""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from hashlib import sha256
from inspect import iscoroutinefunction
from threading import Lock
from time import monotonic

from .domain import canonical_json
from .retrieval.semantic import SemanticVectorSpec
from .model_routing import ModelBinding, ModelRouter, RouteRequest, RouteUnavailable
from .retrieval.evidence_research_contracts import CallAllowance, ReaderAssessment


@dataclass(frozen=True, slots=True)
class ExecutionReceipt:
    """Operational telemetry only. Completion is not a quality label."""

    adapter_id: str
    task: str
    workload: str
    outcome: str
    counted_input: int | None
    elapsed_ms: int


class ModelRuntime:
    """Share this instance across calls that must share a deployment limit.

    authorize(binding, request, args) must positively confirm the grant for
    these exact arguments at dispatch. Both host callbacks are read-only.
    count_input(binding, args) is synchronous and local; no remote token probe.
    """

    def __init__(
        self,
        router: ModelRouter,
        *,
        authorize: Callable[[ModelBinding, RouteRequest, tuple], Awaitable[bool]],
        count_input: Callable[[ModelBinding, tuple], int],
    ) -> None:
        if (not callable(count_input) or iscoroutinefunction(count_input)
                or iscoroutinefunction(getattr(count_input, "__call__", None))):
            raise TypeError("synchronous local counter required")
        self._router = router
        self._authorize = authorize
        self._count = count_input
        self._lock = Lock()
        self._active = {}
        self._receipts = deque(maxlen=128)

    @property
    def receipts(self) -> tuple[ExecutionReceipt, ...]:
        """Last 128 attempts, including denied or cancelled calls; never input text."""
        with self._lock:
            return tuple(self._receipts)

    def bind(self, request: RouteRequest):
        binding = self._router.resolve(request)
        if request.task == "extractor" and request.extract_method is None:
            raise ValueError("execution requires an explicit extractor method")
        key = request.extract_method or request.task
        port = {
            "extract": _Claims, "generate_atoms": _Generator, "verifier": _Reviewer,
            "reranker": _Reranker, "embedding": _Embedding, "reader": BoundReader,
        }[key]
        return port(self, binding, request)

    def bind_semantic(
        self, request: RouteRequest, spec: SemanticVectorSpec, *,
        document_prefix: str = "", query_prefix: str = "",
    ):
        """Reserve one deployment for both sides of a persistent vector space.

        Use a plain text embedding adapter. Prefixes are applied before counting
        and authorizing input. Pin the weights/tokenizer in embedding_version.
        """
        if request.task != "embedding" or not isinstance(spec, SemanticVectorSpec):
            raise ValueError("semantic encoding requires an embedding deployment and spec")
        if any(type(p) is not str or len(p) > 1024 for p in (document_prefix, query_prefix)):
            raise ValueError("invalid semantic prefix")
        port = self.bind(request)
        if port.dimensions != spec.dimension:
            raise ValueError("semantic dimension differs from deployment")
        identity = canonical_json([
            port._binding.endpoint, port._binding.adapter_id, request.workload,
            spec.embedding_version, document_prefix, query_prefix,
        ])
        version = "routed/" + sha256(identity.encode()).hexdigest()
        return _SemanticEncoder(
            port, replace(spec, embedding_version=version), document_prefix, query_prefix
        )

    async def _invoke(self, port, method, args, batch_size=1, *,
                      expected_count=None, before_dispatch=None):
        binding, request = port._binding, port._request
        key = (binding.endpoint, binding.adapter_id)
        started = monotonic()
        status, counted, acquired = "rejected", None, False
        limit = min(binding.max_concurrency, request.concurrency)
        try:
            if batch_size > request.batch_size:
                raise ValueError("model batch exceeds reservation")
            with self._lock:
                limits = self._active.setdefault(key, [])
                if len(limits) >= min(limit, min(limits, default=limit)):
                    raise RouteUnavailable("deployment already at capacity")
                limits.append(limit)
                acquired = True

            ms = request.max_latency_ms
            if request.task == "reader":
                ms = args[-1].remaining_ms if ms is None else min(ms, args[-1].remaining_ms)
            if ms == 0:
                raise TimeoutError
            delay = None if ms is None else ms / 1000
            async with asyncio.timeout(delay) as timeout:
                # Snapshot mutable metadata before the first await.
                args = deepcopy(args)
                value = self._count(binding, args)
                if type(value) is not int or not 0 <= value <= request.input_tokens:
                    raise ValueError("invalid or over-budget model input")
                counted = value
                if expected_count is not None and counted != expected_count:
                    raise ValueError("reader input count changed after selection")
                if request.task == "reader" and counted > args[-1].input_tokens:
                    raise ValueError("reader input exceeds allowance")
                if await self._authorize(binding, request, args) is not True:
                    raise PermissionError("model dispatch not authorized")
                if before_dispatch is not None:
                    await before_dispatch()
                if timeout.expired() or (delay is not None and monotonic() - started >= delay):
                    raise TimeoutError
                if not binding._eligible(request) or not port._matches():
                    raise RouteUnavailable("model binding changed")
                status = "failed"
                call = binding.adapter if method is None else getattr(binding.adapter, method)
                result = await call(*args)
                if timeout.expired() or (delay is not None and monotonic() - started >= delay):
                    raise TimeoutError
                if not port._matches():
                    raise RouteUnavailable("model binding changed during dispatch")
                if request.task == "reader":
                    port._check_usage(result, args[-1])
                status = "completed"
                return result
        except TimeoutError:
            status = "timed_out"
            raise
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        finally:
            with self._lock:
                if acquired:
                    self._active[key].remove(limit)
                    if not self._active[key]:
                        del self._active[key]
                self._receipts.append(ExecutionReceipt(
                    binding.adapter_id, binding.task, binding.workload, status, counted,
                    int((monotonic() - started) * 1000),
                ))


@dataclass(frozen=True, slots=True)
class _Port:
    _runtime: ModelRuntime
    _binding: ModelBinding
    _request: RouteRequest

    def _matches(self):
        return True


class _Reranker(_Port):
    async def rerank(self, query, candidates):
        return await self._runtime._invoke(self, "rerank", (query, candidates), len(candidates))


class _Embedding(_Port):
    def __init__(self, runtime, binding, request):
        super().__init__(runtime, binding, request)
        object.__setattr__(self, "dimensions", binding.adapter.dimensions)

    def _matches(self):
        return self.dimensions == self._binding.adapter.dimensions

    async def embed(self, texts):
        if isinstance(texts, (str, bytes)):
            raise TypeError("sequence of texts required")
        return await self._runtime._invoke(self, "embed", (texts,), len(texts))

    async def embed_for_retrieval(self, query, documents):
        if not callable(getattr(self._binding.adapter, "embed_for_retrieval", None)):
            return await self.embed((query, *documents))
        return await self._runtime._invoke(
            self, "embed_for_retrieval", (query, documents), 1 + len(documents)
        )


@dataclass(frozen=True, slots=True)
class _SemanticEncoder:
    port: _Embedding
    spec: SemanticVectorSpec
    document_prefix: str
    query_prefix: str

    def vector_spec(self):
        return self.spec

    async def embed(self, texts):
        return await self.port.embed(tuple(self.document_prefix + text for text in texts))

    async def embed_query(self, text):
        vector, = await self.port.embed((self.query_prefix + text,))
        return vector


class _Claims(_Port):
    def __getattr__(self, name):
        if name == "extract_with_report" and callable(getattr(self._binding.adapter, name, None)):
            return self._extract_with_report
        raise AttributeError(name)

    async def _extract_with_report(self, event):
        return await self._runtime._invoke(self, "extract_with_report", (event,))

    async def extract(self, event):
        return await self._runtime._invoke(self, "extract", (event,))


class _AtomPort(_Port):
    def __init__(self, runtime, binding, request):
        super().__init__(runtime, binding, request)
        object.__setattr__(self, "version", binding.adapter.version)

    def _matches(self):
        return self.version == self._binding.adapter.version

    def __getattr__(self, name):
        # Preserve the host's scope check and the pipeline's source fences.
        if name in {"calls", "processing_sources", "processing_snapshot", "validate_processing"}:
            return getattr(self._binding.adapter, name)
        raise AttributeError(name)


class _Generator(_AtomPort):
    @property
    def schema_bound(self):
        return getattr(self._binding.adapter, "schema_bound", False)

    def with_schema(self, specs, *, strict):
        # Keep the registered deployment, including its measurements and guards.
        # A schema-aware adapter must already be bound to these exact hints.
        adapter = self._binding.adapter
        if callable(getattr(adapter, "with_schema", None)):
            matches = getattr(adapter, "matches_schema", None)
            if not callable(matches) or matches(specs, strict=strict) is not True:
                raise ValueError("register the deployment with the requested schema first")
        return self

    async def generate_atoms(self, event):
        return await self._runtime._invoke(self, "generate_atoms", (event,))


class _Reviewer(_AtomPort):
    async def review_atoms(self, event, candidates):
        return await self._runtime._invoke(
            self, "review_atoms", (event, candidates), len(candidates)
        )


class _DeliveryChanged(Exception):
    pass


class BoundReader(_Port):
    """Reader returned by ModelRuntime.bind for one route and deployment."""

    @property
    def exact_input_budget(self):
        """Combined selection and reading require exact per-deployment counters."""
        if self._binding.count_mode != "exact" or not self._request.output_tokens:
            raise ValueError("shared evidence budget requires exact counting and reserved output")
        return self._request.input_tokens

    def _evidence_allowance(self, query, budget):
        route = self._request
        return CallAllowance(query.request_id, budget, route.output_tokens + route.reasoning_tokens,
                             1, route.max_latency_ms if route.max_latency_ms is not None else 30000)

    def evidence_counter(self, query, budget):
        """Local template counting only. No permission to call the model is conferred."""
        if type(budget) is not int or not 1 <= budget <= self.exact_input_budget:
            raise ValueError("invalid evidence input budget")
        allowance = self._evidence_allowance(query, budget)
        return lambda prompt: self._runtime._count(self._binding, (prompt, (), allowance))

    async def read_evidence(self, query, bundle, premises, *, guard, item_limit, search_limit,
                            input_budget=None):
        """The bound adapter receives (canonical JSON prompt, (), allowance)."""
        from .retrieval.delivery_guard import snapshot_delivery_bundle
        from .retrieval.minimum_evidence import EvidenceAnswer, minimum_evidence, still_available
        from .retrieval.evidence_research_reader import ExtractiveEvidenceReader, GenerativeEvidenceReader

        if query.valid_at is not None or query.known_at is not None:
            raise ValueError("requires a current query")
        route = self._request
        if not route.output_tokens:
            raise ValueError("reader output reservation required")
        budget = route.input_tokens
        if input_budget is not None:
            if type(input_budget) is not int or input_budget < 0:
                raise ValueError("invalid remaining input budget")
            budget = min(budget, input_budget)
            if not budget:
                return EvidenceAnswer("over_budget")
        allowance = self._evidence_allowance(query, budget)
        fits_output = None
        adapter = self._binding.adapter
        if isinstance(adapter, ExtractiveEvidenceReader):
            def fits_output(prompt):
                return adapter.can_complete(prompt, route.output_tokens)
        snapshot = snapshot_delivery_bundle(bundle)
        packet = minimum_evidence(
            snapshot, query.text, premises, item_limit=item_limit, search_limit=search_limit,
            input_budget=budget, fits_output=fits_output,
            count_input=lambda prompt: self._runtime._count(self._binding, (prompt, (), allowance)),
        )
        if packet.status != "covered":
            return EvidenceAnswer(packet.status)

        async def recheck():
            if not await still_available(guard, query, snapshot):
                raise _DeliveryChanged

        try:
            reply = await self._runtime._invoke(
                self, None, (packet.prompt, (), allowance),
                expected_count=packet.input_tokens, before_dispatch=recheck,
            )
        except _DeliveryChanged:
            return EvidenceAnswer("delivery_changed", counted_input=packet.input_tokens)
        usage = dict(model_calls=1, counted_input=packet.input_tokens,
                     input_tokens=reply.input_tokens, output_tokens=reply.output_tokens)
        if not await still_available(guard, query, snapshot):
            return EvidenceAnswer("delivery_changed", **usage)
        if reply.gaps or reply.answer.strip() in ("", "[]", "{}", "null"):
            return EvidenceAnswer("abstained", **usage)
        # Only host-generated references to the selected input are returned.
        answer = reply.answer
        if isinstance(self._binding.adapter, ExtractiveEvidenceReader):
            answer = self._binding.adapter.complete_answer(packet.prompt, answer, route.output_tokens)
            if answer is None:
                return EvidenceAnswer("incomplete_answer", **usage)
        if isinstance(adapter, GenerativeEvidenceReader):
            # Preserve the complete host input provenance. Model-selected
            # citations are a separate, unverified proposal over those spans.
            if (len(reply.supports) != 1 or reply.supports[0].requirement_id != "answer"
                    or not reply.supports[0].evidence_keys):
                return EvidenceAnswer("abstained", **usage)
            keys = reply.supports[0].evidence_keys
            allowed = {str(i): ref for i, ref in enumerate(packet.citations, 1)}
            if len(set(keys)) != len(keys) or any(key not in allowed for key in keys):
                return EvidenceAnswer("abstained", **usage)
            if not adapter.answer_fits(answer, route.output_tokens):
                return EvidenceAnswer("incomplete_answer", **usage)
            return EvidenceAnswer("proposed", answer, packet.citations,
                                  reader_answer=answer, answer_source="reader",
                                  reader_citations=tuple(allowed[key] for key in keys), **usage)
        return EvidenceAnswer("answered", answer, packet.citations, reader_answer=reply.answer,
                              answer_source="reader" if answer == reply.answer else "evidence",
                              **usage)

    @property
    def input_overhead_bytes(self):
        return getattr(self._binding.adapter, "input_overhead_bytes", 0)

    async def __call__(self, contract, records, allowance):
        if (type(allowance) is not CallAllowance
                or type(allowance.max_model_calls) is not int or allowance.max_model_calls != 1
                or any(type(n) is not int or n < 0 for n in (
                    allowance.input_tokens, allowance.max_output_tokens, allowance.remaining_ms
                ))):
            raise ValueError("reader requires one accounted model call")
        request = self._request
        cap = min(allowance.max_output_tokens, request.output_tokens + request.reasoning_tokens)
        if cap <= request.reasoning_tokens:
            raise ValueError("insufficient reader output reservation")
        return await self._runtime._invoke(
            self, None, (contract, records, replace(allowance, max_output_tokens=cap))
        )

    def _check_usage(self, result, allowance):
        if type(result) is not ReaderAssessment or result.model_calls != 1:
            raise ValueError("one accounted reader assessment required")
        input_cap = min(self._request.input_tokens, allowance.input_tokens)
        if ((result.input_tokens is not None and result.input_tokens > input_cap)
                or (result.output_tokens is not None
                    and result.output_tokens > allowance.max_output_tokens)):
            raise ValueError("reader usage exceeds reservation")
