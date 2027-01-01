"""Count the complete, host-rendered reader input around one ordinary recall."""

from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from inspect import iscoroutinefunction

from .chat import ModelProfile
from .domain import MemoryBundle
from .retrieval.delivery_guard import snapshot_delivery_bundle
from .retrieval.model_contracts import ModelError, count, digest
from .retrieval.packing import token_estimate


@dataclass(frozen=True, slots=True)
class ReaderProfile:
    """Trusted synchronous callbacks only. Never dispatch, log or retain evidence.

    Render the same full request twice, first without evidence (None), then
    with the final guarded bundle. Exclude diagnostic metadata from the prompt.
    """

    profile: ModelProfile
    render_payload: Callable[[str, MemoryBundle | None], str]
    count_payload: Callable[[str], int] | None = None
    approve_counter: Callable[[ModelProfile, Callable], bool] | None = None
    allow_estimate: bool = False

    def __post_init__(self):
        callbacks = self.render_payload, self.count_payload, self.approve_counter
        if (type(self.profile) is not ModelProfile or not callable(self.render_payload)
                or any(iscoroutinefunction(c) for c in callbacks)
                or type(self.allow_estimate) is not bool):
            raise ModelError("invalid_reader_binding")
        if self.count_payload is None:
            if not self.allow_estimate or self.approve_counter is not None:
                raise ModelError("exact_token_counter_required")
        elif not callable(self.count_payload) or not callable(self.approve_counter):
            raise ModelError("token_binding_verifier_required")

    def _measure(self, question, bundle):
        failure = "reader_render_failed"
        try:
            packet = self.render_payload(question, bundle)
            if type(packet) is not str or not packet:
                raise ValueError
            failure = "reader_input_byte_budget_exceeded"
            body = packet.encode()
            if len(body) > self.profile.max_input_bytes:
                raise ValueError
            if self.count_payload is None:
                tokens = token_estimate(packet)
            else:
                failure = "model_token_binding_unapproved"
                if self.approve_counter(self.profile, self.count_payload) is not True:
                    raise ValueError
                failure = "invalid_model_token_count"
                tokens = count(self.count_payload(packet))
                if not 1 <= tokens <= 1048576:
                    raise ValueError
                failure = "model_token_binding_unapproved"
                if self.approve_counter(self.profile, self.count_payload) is not True:
                    raise ValueError
            return tokens, sha256(body).hexdigest()
        except Exception:
            raise ModelError(failure) from None

    def budget(self, question, host_limit, request_limit):
        base, _ = self._measure(question, None)
        available = self.profile.context_tokens - self.profile.output_tokens - base
        for cap in (host_limit, request_limit):
            if cap is not None:
                available = min(available, count(cap))
        if available < 64:
            raise ModelError("insufficient_reader_budget")
        return base, available

    def finalize(self, question, bundle, base, budget, *, lossless=None):
        # Callbacks must not be able to mutate the verified result.
        tokens, fingerprint = self._measure(question, snapshot_delivery_bundle(bundle))
        if tokens > base + budget or tokens + self.profile.output_tokens > self.profile.context_tokens:
            raise ModelError("reader_input_token_budget_exceeded")
        receipt = dict(
            profile_sha256=digest(asdict(self.profile)), payload_sha256=fingerprint,
            context_tokens=self.profile.context_tokens, reserved_output_tokens=self.profile.output_tokens,
            base_tokens=base, memory_budget=budget, input_tokens=tokens,
        )
        result = replace(bundle, retrieval_metadata={
            **bundle.retrieval_metadata,
            "token_count_mode": "exact" if self.count_payload is not None else "estimated",
            "reader_budget": receipt,
        })
        # A pre-existing lossless counter may include serialized diagnostics.
        # Preserve its fixed point, or decline the incompatible delivery.
        if bundle.retrieval_metadata.get("packing_final_delivery_recounted"):
            if lossless is None or lossless.measure_bundle(snapshot_delivery_bundle(result)) != bundle.token_estimate:
                raise ModelError("reader_budget_recount_mismatch")
        return result
