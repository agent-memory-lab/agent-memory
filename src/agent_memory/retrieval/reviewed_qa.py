"""Explicit, guarded QA over an initialized local memory. No default routing changes."""
import re
from dataclasses import replace

from ..domain import MemoryQuery
from .coverage_plan import _mask_nested
from .evidence_research import EvidenceResearchLoop
from .evidence_research_adapters import SQLiteResearchBackend
from .evidence_research_contracts import EvidenceRequirement, QueryContract, ResearchLimits
from .evidence_research_reader import (
    BoundedJsonPremiseVerifier, BoundedJsonQuestionPlanner, BoundedJsonResearchReader,
)
from .temporal_join import DayJoinResolver

_WH = re.compile(
    r"\b(?:who|whose|when|where|what|which|why|how)\b|谁|何时|何地|哪里|哪[里个天日种些]|"
    r"哪$|什么|多少|几[点时天次]|为何|如何|是否|有没有|多久", re.I,
)
_BREAK = re.compile(
    r"(?:[、。,.，;；?？]\s*(?:and\s+|以及|并且)?|\band\s+(?=(?:who|whose|when|where|what|"
    r"which|why|how)\b)|以及|并且)", re.I,
)
_DAY_INTERVAL = re.compile(
    r"\b(?:how many (?:calendar )?days|days? (?:apart|between|elapsed|from)|"
    r"how (?:long|much time)\b.{0,180}\b(?:between|from|after|before|since|until|take))\b|"
    r"(?:几|多少)(?:个自然)?天|(?:相隔|间隔|历时|经过)(?:几日|多久|多长时间)|"
    r"从.{1,120}(?:到|至).{1,120}(?:多久|多长时间)", re.I,
)
_LIST_JOIN = re.compile(r"[、，,]|以及|和|与")
_LIST_END = re.compile(r"分别(?:是|为)(?:什么|多少|哪里|哪天|何时)[？?。]?$")


def _parts(text, masked):
    # An explicit parallel list with a shared question word has a different
    # shape from "who ordered tea and coffee?". Never split quoted list items.
    tail = _LIST_END.search(masked)
    if tail:
        start, parts = 0, []
        for sep in _LIST_JOIN.finditer(masked, 0, tail.start()):
            parts.append(text[start:sep.start()].strip())
            start = sep.end()
        parts.append(text[start:tail.start()].strip())
        if len(parts) > 1 and all(parts):
            return parts
    # A qualifier or a courtesy prefix does not invalidate later questions.
    # Preserve these spans in the first request. Keep non-questions with
    # their preceding clause instead of silently throwing them away.
    parts, left, start, end = [], 0, 0, 0
    seen = False
    for sep in [*_BREAK.finditer(masked), None]:
        right = sep.start() if sep else len(text)
        if _WH.search(masked[start:right].strip()):
            if seen:
                parts.append(text[left:end].strip())
                left = start
            seen = True
        if sep:
            start, end = sep.end(), sep.start()
    if seen:
        parts.append(text[left:].strip(" ，,、。.;；？?"))
    return parts


def decompose_question(query, *, limits=ResearchLimits()):
    """Preserve the full question. Only split independent explicit requests.

    Search text is a retrieval hint, never authority for identity, time or scope.
    Ambiguous coordination retains the existing endpoint/fact contract.
    """
    if type(query) is not MemoryQuery or len(query.text) > 4096:
        raise ValueError("bounded_memory_query_required")
    masked = _mask_nested(query.text)
    parts = _parts(query.text, masked)
    if _DAY_INTERVAL.search(masked):
        if len(parts) > 1:
            raise ValueError("mixed_day_join_requires_explicit_contract")
        raise ValueError("host_day_join_required")
    if len(parts) > 1:
        return QueryContract(query, tuple(
            EvidenceRequirement(f"part-{i}", part)
            for i, part in enumerate(parts, 1)
        ), limits=limits)
    return replace(QueryContract.for_question(query), limits=limits)


async def answer_reviewed_question(
    memory, query, *, reader_transport, verifier_transport, count_prompt_tokens,
    receipt_observer, limits=ResearchLimits(), day_join=None, planner_transport=None,
    compact_references=False,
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
        if len(_parts(query.text, _mask_nested(query.text))) > 1:
            raise ValueError("mixed_day_join_requires_explicit_contract")
        contract = day_join.plan.contract
        if contract.query != query or contract.limits != limits:
            raise ValueError("day_join_query_or_limits_mismatch")
    if callable(handles) and any(handles(r.search_text) for r in contract.requirements):
        raise ValueError("use_configured_question_route")
    planner = None
    if (planner_transport is not None and len(contract.requirements) == 1
            and contract.requirements[0].id == "fact"):
        planner = BoundedJsonQuestionPlanner(
            planner_transport, count_prompt_tokens=count_prompt_tokens,
            receipt_observer=receipt_observer,
        )
    reader = BoundedJsonResearchReader(
        reader_transport, count_prompt_tokens=count_prompt_tokens,
        strict_receipts=True, receipt_observer=receipt_observer, compact_references=compact_references,
    )
    verifier = BoundedJsonPremiseVerifier(
        verifier_transport, count_prompt_tokens=count_prompt_tokens,
        receipt_observer=receipt_observer, compact_references=compact_references,
    )
    return await EvidenceResearchLoop(
        SQLiteResearchBackend.from_memory(memory), reader, premise_verifier=verifier,
        temporal_resolver=day_join, day_join_verifier=day_join,
    ).answer(contract, question_planner=planner)
