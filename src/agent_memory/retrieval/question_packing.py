"""Opt-in selection for host-declared evidence needs with a full reader-input budget."""

from dataclasses import dataclass, replace

from .evidence_research_contracts import QueryContract
from .lossless_packing import LosslessBudget
from .packing import pack_native_evidence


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
    """Retain native dependencies and retry selection under a smaller content allowance."""
    if not isinstance(budget, LosslessBudget):
        raise ValueError("question packing requires a complete reader-input counter")
    empty = budget.measure((), ())
    if empty > query.token_budget:
        raise ValueError("reader overhead exceeds token budget")
    content_budget = query.token_budget
    limit = query.limit
    while True:
        packed = pack_native_evidence(
            replace(query, token_budget=content_budget, limit=limit),
            current,
            candidates,
            version=plan.version,
        )
        tokens = budget.measure(packed.state, packed.items)
        if tokens <= query.token_budget:
            break
        if content_budget > 64:
            content_budget = max(64, content_budget // 2)
        elif len(packed.items) > 1 and limit > 1:
            limit = max(1, min(limit - 1, len(packed.items) // 2))
        elif packed.state:
            current = packed.state[: len(packed.state) // 2]
        else:
            packed = pack_native_evidence(query, (), (), version=plan.version)
            tokens = empty
            break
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
