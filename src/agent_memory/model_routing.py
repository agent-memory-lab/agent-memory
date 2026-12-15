"""Host-scoped model selection. Resolution never dispatches, retries or changes endpoints.

The host binds immutable deployment IDs, task/workload measurements and per-request
cost/latency bounds in a common currency. Capacity and count modes are
declarations. The caller still enforces authorization, usage and deadlines at dispatch.
"""

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from fractions import Fraction
from inspect import iscoroutinefunction

from .ports import (
    AtomGenerator,
    AtomReviewer,
    ClaimExtractor,
    EmbeddingProvider,
    Reranker,
    implements_port_method,
)

_PORTS = {
    "extractor": ((ClaimExtractor, "extract"), (AtomGenerator, "generate_atoms")),
    "embedding": ((EmbeddingProvider, "embed"),),
    "reranker": ((Reranker, "rerank"),),
    "reader": (),  # async callable, e.g. BoundedJsonResearchReader
    "verifier": ((AtomReviewer, "review_atoms"),),
}
_MODES = {"unknown": 0, "estimated": 1, "exact": 2}


def _identifier(value):
    return type(value) is str and bool(value) and value.isprintable() and value.strip() == value


def _within(value, limit):
    return limit is None or (value is not None and value <= limit)


def _validate(spec, mode, *, positive, counts, limits):
    if not _identifier(spec.task) or spec.task not in _PORTS or not _identifier(spec.endpoint):
        raise ValueError("invalid task or endpoint")
    if not _identifier(spec.workload):
        raise ValueError("invalid workload")
    if type(mode) is not str or mode not in _MODES:
        raise ValueError("invalid count mode")
    if type(spec.structured) is not bool or type(spec.tools) is not bool:
        raise ValueError("invalid feature flag")
    if any(type(n) is not int or n < 1 for n in positive):
        raise ValueError("invalid capacity")
    known = counts + tuple(n for n in limits if n is not None)
    if any(type(n) is not int or n < 0 for n in known):
        raise ValueError("invalid budget or sample count")


@dataclass(frozen=True, slots=True, kw_only=True)
class RouteRequest:
    """Authorize IDs for this task, workload and endpoint. Output excludes reasoning."""

    task: str
    endpoint: str
    authorized_ids: frozenset[str]
    input_tokens: int
    output_tokens: int
    workload: str = "default"
    reasoning_tokens: int = 0
    structured: bool = False
    tools: bool = False
    batch_size: int = 1
    concurrency: int = 1
    max_cost_microunits: int | None = None
    max_latency_ms: int | None = None
    min_count_mode: str = "unknown"
    min_samples: int = 0
    extract_method: str | None = None

    def __post_init__(self):
        _validate(
            self, self.min_count_mode,
            positive=(self.batch_size, self.concurrency),
            counts=(self.input_tokens, self.output_tokens, self.reasoning_tokens, self.min_samples),
            limits=(self.max_cost_microunits, self.max_latency_ms),
        )
        if type(self.authorized_ids) not in (set, frozenset) or not all(
            _identifier(key) for key in self.authorized_ids
        ):
            raise ValueError("explicit adapter ID set required")
        object.__setattr__(self, "authorized_ids", frozenset(self.authorized_ids))
        if self.extract_method is not None and (
            self.task != "extractor" or self.extract_method not in ("extract", "generate_atoms")
        ):
            raise ValueError("invalid extractor port")


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelBinding:
    """Measurements cover one task/workload. max_output_tokens includes reasoning.

    An optional adapter must disable thinking when the request reserves zero tokens.
    The host enforces the selected mode and budget on the actual request.
    """

    adapter_id: str
    endpoint: str
    task: str
    adapter: (
        ClaimExtractor | AtomGenerator | EmbeddingProvider | Reranker | AtomReviewer
        | Callable[..., Awaitable[object]]
    ) = field(repr=False)
    context_tokens: int
    max_output_tokens: int
    workload: str = "default"
    reasoning_mode: str = "optional"
    max_reasoning_tokens: int = 0
    structured: bool = False
    tools: bool = False
    max_batch: int = 1
    max_concurrency: int = 1
    cost_microunits: int | None = None
    latency_ms: int | None = None
    count_mode: str = "unknown"
    successes: int = 0
    samples: int = 0

    def __post_init__(self):
        _validate(
            self, self.count_mode,
            positive=(self.context_tokens, self.max_batch, self.max_concurrency),
            counts=(self.successes, self.samples, self.max_output_tokens,
                    self.max_reasoning_tokens),
            limits=(self.cost_microunits, self.latency_ms),
        )
        if not _identifier(self.adapter_id) or self.successes > self.samples:
            raise ValueError("invalid adapter ID or success counts")
        if not self.max_reasoning_tokens <= self.max_output_tokens <= self.context_tokens:
            raise ValueError("invalid output reservation")
        if type(self.reasoning_mode) is not str or self.reasoning_mode not in (
            "off", "optional", "required"
        ):
            raise ValueError("invalid reasoning mode")
        if self.reasoning_mode == "required" and self.max_reasoning_tokens == 0:
            raise ValueError("mandatory reasoning requires a positive token budget")
        if isinstance(self.adapter, type) or not self._supports(None):
            raise ValueError("adapter does not implement task port")

    def _supports(self, method):
        if self.task == "reader":
            return iscoroutinefunction(self.adapter) or iscoroutinefunction(
                getattr(self.adapter, "__call__", None)
            )
        for port, name in _PORTS[self.task]:
            if method is not None and name != method:
                continue
            if not implements_port_method(self.adapter, port, name):
                continue
            if not iscoroutinefunction(getattr(self.adapter, name)):
                continue
            if port is EmbeddingProvider:
                dimensions = getattr(self.adapter, "dimensions", None)
                return type(dimensions) is int and dimensions > 0
            if port in (AtomGenerator, AtomReviewer):
                version = getattr(self.adapter, "version", None)
                return type(version) is str and 1 <= len(version) <= 128
            return True
        return False

    @property
    def success_rate(self) -> float | None:
        return self.successes / self.samples if self.samples else None

    def _eligible(self, req):
        output = req.output_tokens + req.reasoning_tokens
        return (
            self.task == req.task and self.endpoint == req.endpoint
            and self.workload == req.workload
            and self.adapter_id in req.authorized_ids
            and self.samples >= req.min_samples
            and _MODES[self.count_mode] >= _MODES[req.min_count_mode]
            and req.input_tokens + output <= self.context_tokens
            and output <= self.max_output_tokens
            and req.reasoning_tokens <= self.max_reasoning_tokens
            and (self.reasoning_mode != "required" or req.reasoning_tokens > 0)
            and (self.reasoning_mode != "off" or req.reasoning_tokens == 0)
            and (not req.structured or self.structured)
            and (not req.tools or self.tools)
            and req.batch_size <= self.max_batch and req.concurrency <= self.max_concurrency
            and _within(self.cost_microunits, req.max_cost_microunits)
            and _within(self.latency_ms, req.max_latency_ms)
            and self._supports(req.extract_method)
        )

    def _rank(self):
        # Recorded zero and unknown are distinct. Only compare like-for-like task samples.
        return (
            not self.samples, -Fraction(self.successes, self.samples or 1),
            -self.samples, -_MODES[self.count_mode],
            self.cost_microunits is None, self.cost_microunits,
            self.latency_ms is None, self.latency_ms, self.adapter_id,
        )


class RouteUnavailable(LookupError):
    """The host must explicitly change constraints before trying a different route."""


class ModelRouter:
    def __init__(self, bindings: Iterable[ModelBinding]):
        self._bindings = tuple(bindings)
        seen = set()
        for binding in self._bindings:
            if type(binding) is not ModelBinding:
                raise TypeError("expected a model binding")
            key = binding.task, binding.adapter_id, binding.workload
            if key in seen:
                raise ValueError("duplicate task, adapter ID and workload")
            seen.add(key)

    def resolve(self, request: RouteRequest) -> ModelBinding:
        if type(request) is not RouteRequest:
            raise TypeError("expected a route request")
        candidates = (item for item in self._bindings if item._eligible(request))
        choice = min(candidates, key=ModelBinding._rank, default=None)
        if choice is None:
            raise RouteUnavailable("no eligible model for this request")
        return choice
