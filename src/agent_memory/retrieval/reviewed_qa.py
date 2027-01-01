"""Explicit, guarded QA over an initialized local memory. No default routing changes."""
import re
from dataclasses import replace

from ..domain import MemoryQuery
from .coverage_plan import _mask_nested
from .evidence_research import EvidenceResearchLoop
from .evidence_research_adapters import SQLiteResearchBackend
from .evidence_research_contracts import EvidenceRequirement, QueryContract, ResearchLimits
from .evidence_research_reader import BoundedJsonPremiseVerifier, BoundedJsonResearchReader
from .temporal_join import DayJoinResolver

_WH = re.compile(
    r"\b(?:who|whose|when|where|what|which|why|how)\b|谁|何时|何地|哪里|哪[里个天日种些]|"
    r"什么|多少|几[点时天次]|为何|如何|是否|有没有", re.I,
)
_BREAK = re.compile(
    r"(?:[,，;；?？]\s*(?:and\s+|以及|并且)?|\band\s+(?=(?:who|whose|when|where|what|"
    r"which|why|how)\b)|以及|并且)", re.I,
)
_DAY_INTERVAL = re.compile(
    r"\b(?:how many days|days? (?:apart|between|elapsed))\b|(?:几|多少)天|相隔几日", re.I,
)


def decompose_question(query, *, limits=ResearchLimits()):
    """Preserve the full question. Only split independent explicit requests.

    Search text is a retrieval hint, never authority for identity, time or scope.
    Ambiguous coordination retains the existing endpoint/fact contract.
    """
    if type(query) is not MemoryQuery or len(query.text) > 4096:
        raise ValueError("bounded_memory_query_required")
    masked = _mask_nested(query.text)
    if _DAY_INTERVAL.search(masked):
        raise ValueError("host_day_join_required")
    spans = []
    start = 0
    for match in _BREAK.finditer(masked):
        if masked[start:match.start()].strip():
            spans.append((start, match.start()))
        start = match.end()
    if masked[start:].strip():
        spans.append((start, len(masked)))
    if len(spans) > 1 and all(_WH.search(masked, a, b) for a, b in spans):
        return QueryContract(query, tuple(
            EvidenceRequirement(f"part-{i}", query.text[a:b].strip())
            for i, (a, b) in enumerate(spans, 1)
        ), limits=limits)
    return replace(QueryContract.for_question(query), limits=limits)


async def answer_reviewed_question(
    memory, query, *, reader_transport, verifier_transport, count_prompt_tokens,
    receipt_observer, limits=ResearchLimits(), day_join=None,
):
    """Run two independently dispatched model calls per wave on the native backend.

    The trusted host controls both transports, template counting, timeouts and
    the receipt ledger. Dispatch errors and unknown usage must be retained by
    that host. A successful second opinion is not a calibrated entailment proof.
    """
    memory._require_initialized()
    if type(query) is not MemoryQuery or type(limits) is not ResearchLimits:
        raise ValueError("typed_query_and_limits_required")
    handles = getattr(memory.provider, "handles_fact_question", None)
    if memory._recall_pipeline is not None or (callable(handles) and handles(query.text)):
        raise ValueError("use_configured_question_route")
    if not callable(reader_transport) or reader_transport is verifier_transport:
        raise ValueError("independent_reader_and_verifier_required")
    if day_join is None:
        contract = decompose_question(query, limits=limits)
    else:
        if type(day_join) is not DayJoinResolver:
            raise ValueError("typed_day_join_required")
        contract = day_join.plan.contract
        if contract.query != query or contract.limits != limits:
            raise ValueError("day_join_query_or_limits_mismatch")
    reader = BoundedJsonResearchReader(
        reader_transport, count_prompt_tokens=count_prompt_tokens,
        strict_receipts=True, receipt_observer=receipt_observer,
    )
    verifier = BoundedJsonPremiseVerifier(
        verifier_transport, count_prompt_tokens=count_prompt_tokens,
        receipt_observer=receipt_observer,
    )
    return await EvidenceResearchLoop(
        SQLiteResearchBackend.from_memory(memory), reader, premise_verifier=verifier,
        temporal_resolver=day_join, day_join_verifier=day_join,
    ).answer(contract)
