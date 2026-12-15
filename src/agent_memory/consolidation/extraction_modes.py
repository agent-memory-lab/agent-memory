"""Opt-in proposal modes for the existing atom extraction and admission path.

Pass both policy.pipeline(generator, reviewer) and policy to extract_atoms.
The host supplies the generator. Its own restrictions always apply, including
any fixed vocabulary. A schema-free generator must support open proposals.
"""

from collections.abc import Sequence
from typing import Literal

from ..domain import PredicateSpec
from ..ports import AtomGenerator, AtomReviewer
from .admission import AdmissionPolicy
from .atom_extraction import AtomExtractionPipeline


class ExtractionPolicy(AdmissionPolicy):
    """Separate what a generator may propose from what the host may publish.

    Schema-free sends no registry. Guided and strict call an optional synchronous
    generator.with_schema(specs, strict=...) at setup. It must return a versioned
    AtomGenerator with its processing guards intact. Unknown predicates stay
    pending in the two open modes. Strict rejects out-of-schema candidates.
    """

    version = "atom-extraction-policy/1"

    def __init__(
        self,
        predicates: Sequence[PredicateSpec] = (),
        *,
        mode: Literal["schema-free", "guided", "strict"],
    ) -> None:
        if mode not in ("schema-free", "guided", "strict"):
            raise ValueError("unsupported extraction mode")
        super().__init__(predicates)
        if mode != "schema-free" and not self._predicates:
            raise ValueError("guided and strict modes require registered predicates")
        self.mode = mode

    def config_payload(self):
        return {**super().config_payload(), "mode": self.mode}

    def evaluate(self, event, draft, authority):
        action, reasons = super().evaluate(event, draft, authority)
        if self.mode == "strict" and {
            "predicate_not_registered", "value_type_mismatch", "unsupported_value_type"
        }.intersection(reasons):
            return "REJECT", reasons
        return action, reasons

    def pipeline(
        self, generator: AtomGenerator, reviewer: AtomReviewer, **options
    ) -> AtomExtractionPipeline:
        bind = getattr(generator, "with_schema", None)
        if self.mode == "schema-free" and getattr(generator, "schema_bound", False) is True:
            raise ValueError("schema-free mode requires an unbound generator")
        if self.mode != "schema-free" and callable(bind):
            specs = tuple(self._predicates[key] for key in sorted(self._predicates))
            guards = ("processing_sources", "processing_snapshot", "validate_processing")
            required = [name for name in guards if callable(getattr(generator, name, None))]
            generator = bind(specs, strict=self.mode == "strict")
            if not all(callable(getattr(generator, name, None)) for name in required):
                raise ValueError("schema binding dropped a processing guard")
        if not callable(getattr(generator, "generate_atoms", None)):
            raise TypeError("a host-provided atom generator is required")
        return _BoundPipeline(self.config_payload(), generator, reviewer, **options)


class _BoundPipeline(AtomExtractionPipeline):
    """Prevent dispatch with a different registry or admission mode."""

    def __init__(self, config, generator, reviewer, **options):
        super().__init__(generator, reviewer, **options)
        self._config = config

    def input_fingerprint(self, event, *, authority, policy):
        if policy.config_payload() != self._config:
            raise ValueError("extraction policy differs from generator binding")
        return super().input_fingerprint(event, authority=authority, policy=policy)
