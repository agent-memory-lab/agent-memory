"""Opt-in selection for host-declared evidence needs with a full reader-input budget."""

from dataclasses import dataclass, replace

from .evidence_research_contracts import QueryContract
from .lossless_packing import LosslessBudget
from .packing import pack_native_evidence, protect_first_match


@dataclass(frozen=True, slots=True)
class QuestionPacking:
    kind: str
    version: str

    @classmethod
    def for_contract(cls, contract: QueryContract):
        if type(contract) is not QueryContract:
            raise TypeError("a host query contract is required")
        if contract.registered_question is not None:
            raise ValueError("registered questions require their authoritative research view")
        kinds = {r.kind for r in contract.requirements}
        temporal = "temporal" in kinds or (
            contract.query.valid_at is not None or contract.query.known_at is not None
        )
        if temporal and (contract.query.valid_at is None or contract.query.known_at is None):
            raise ValueError("temporal question packing requires both time coordinates")
        if kinds & {"absence", "enumeration"}:
            return cls("collection", "v4")
        if temporal:
            return cls("temporal", "v2")
        if len(contract.requirements) > 1:
            return cls("comparison", "v5")
        return cls("fact", "v2")


def pack_for_question(query, current, candidates, plan, budget: LosslessBudget):
    """Fit native selections to the measured reader input, including its framing."""
    if not isinstance(budget, LosslessBudget):
        raise ValueError("question packing requires a complete reader-input counter")
    packed = _fit(query, current, candidates, plan, budget)
    if plan.kind == "fact" and not current:
        return protect_first_match(candidates, packed, lambda: _fit(
            query, current, candidates, plan, budget, preserve_matches=True,
        ))
    return packed


def _fit(query, current, candidates, plan, budget, *, preserve_matches=False):
    empty = budget.measure((), ())
    if empty > query.token_budget:
        raise ValueError("reader overhead exceeds token budget")
    content_budget = query.token_budget
    limit = query.limit
    rejected_allowance = None

    def measure_selection(allowance, *, grow_matched_context=True):
        selection = pack_native_evidence(
            replace(query, token_budget=allowance, limit=limit),
            current, candidates, version=plan.version,
            preserve_matches=preserve_matches,
            grow_matched_context=grow_matched_context,
        )
        return selection, budget.measure(selection.state, selection.items)

    while True:
        packed, tokens = measure_selection(content_budget)
        if tokens <= query.token_budget:
            break
        if packed.metadata.get("packing_matched_windows"):
            compact, measured = measure_selection(content_budget, grow_matched_context=False)
            if measured <= query.token_budget:
                packed, tokens = compact, measured
                break
        if content_budget > 64:
            rejected_allowance = content_budget
            content_budget = max(64, content_budget // 2)
            continue
        # Changing the item limit or state pool invalidates the previous bracket.
        rejected_allowance = None
        if len(packed.items) > 1 and limit > 1:
            limit = max(1, min(limit - 1, len(packed.items) // 2))
        elif packed.state:
            current = packed.state[: len(packed.state) // 2]
        else:
            packed = pack_native_evidence(query, (), (), version=plan.version)
            tokens = empty
            break
    if rejected_allowance is not None:
        # A different allowance can choose different windows. Measure each probe
        # independently instead of assuming the serialized size is monotonic.
        gap = rejected_allowance - content_budget
        original_state = {claim.id for claim in packed.state}
        for offset in sorted({gap * step // 4 for step in (1, 2, 3)} - {0}):
            trial, measured = measure_selection(content_budget + offset)
            if (measured <= query.token_budget and packing_priority(trial, measured) > packing_priority(packed, tokens)
                    and original_state.issubset(claim.id for claim in trial.state)):
                packed, tokens = trial, measured
    return replace(
        packed,
        tokens=tokens,
        metadata={
            **packed.metadata,
            "question_packing": {
                "kind": plan.kind,
                "version": plan.version,
                "tokenizer": budget.tokenizer,
                "coverage": "partial" if plan.kind == "collection" else "unverified",
            },
        },
    )


def packing_priority(result, tokens):
    """Compare feasible bundles by delivered evidence before filling spare capacity."""
    coverage = result.metadata.get("packing_coverage_plan", {})
    return (coverage.get("covered_groups", 0), result.metadata.get("packing_matched_windows", 0), tokens)
