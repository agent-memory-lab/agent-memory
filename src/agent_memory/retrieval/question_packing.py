"""Opt-in selection for host-declared evidence needs with a full reader-input budget."""

from dataclasses import dataclass, replace

from ..domain import MemoryKind
from .analyzer import query_content_anchors
from .candidate_identity import candidate_identity
from .coverage_plan import MAX_GROUPS
from .evidence_research_contracts import EvidenceRequirement, QueryContract
from .lossless_packing import LosslessBudget
from .packing import pack_native_evidence, protect_first_match


def covered_requirements(packed):
    coverage = packed.metadata.get("packing_coverage_plan", {})
    return {group["id"] for group in coverage.get("groups", ()) if group["covered"]}


async def search_requirements(repository, query, primary, requirements):
    """Acquire only outstanding requirements, sharing the original discovery limit."""
    per_search = min(4, query.limit)
    supplemental = []
    searches = tuple(dict.fromkeys(r.search_text for r in requirements if r.search_text != query.text))[:MAX_GROUPS]
    for index, text in enumerate(searches):
        hits = await repository.search(replace(query, text=text), per_search)
        for hit in hits[:per_search]:
            branch = hit.metadata.get("retrieval_branch") or hit.metadata.get("channel", "semantic")
            supplemental.append(replace(
                hit, metadata={**hit.metadata, "retrieval_branch": f"requirement:{index}:{branch}"}
            ))
    return (*primary[:query.limit * 6 - len(supplemental)], *supplemental) if supplemental else ()


async def search_event_anchors(repository, query):
    """Reuse bounded native search. No supplied source IDs or proposed answers enter search."""
    terms = query_content_anchors(query.text)[:MAX_GROUPS]
    requests = tuple(EvidenceRequirement(str(i), term) for i, term in enumerate(terms)
                     if len(term.encode()) <= 2048)
    hits = await search_requirements(repository, query, (), requests)
    unique = {}
    for item in hits:
        if item.kind == MemoryKind.EVENT:
            unique.setdefault(candidate_identity(item), item)
    return tuple(unique.values())


@dataclass(frozen=True, slots=True)
class QuestionPacking:
    kind: str
    version: str
    requirements: tuple[EvidenceRequirement, ...] = ()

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
            return cls("comparison", "v5", tuple(
                r for r in contract.requirements if "native" in r.allowed_routes
            ))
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
            requirements=plan.requirements, preserve_matches=preserve_matches,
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
            packed = pack_native_evidence(query, (), (), version=plan.version, requirements=plan.requirements)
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
