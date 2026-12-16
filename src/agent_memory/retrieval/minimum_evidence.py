"""Request-local, exact selection of host-declared alternatives after delivery.

Each premise requires one complete alternative. Every span in that alternative
is mandatory, including any qualifications. No independent truth inference.
"""

from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256

from ..domain import MemoryBundle, MemoryKind, canonical_json
from .delivery_guard import require_validated_delivery
from .evidence import MAX_SOURCE_WINDOW_CHARS, SourceEvidence, complete_source_metadata_matches

Alternative = tuple[SourceEvidence, ...]
Premise = tuple[Alternative, ...]


@dataclass(frozen=True, slots=True)
class EvidencePacket:
    status: str
    prompt: str | None = None
    input_tokens: int | None = None


def _bounded(values, limit):
    if type(values) is not tuple or not 1 <= len(values) <= limit:
        raise ValueError("invalid evidence alternatives")


def _sources(bundle):
    require_validated_delivery(bundle)
    if (bundle.current_state or bundle.episodes or bundle.procedures
            or bundle.retrieval_metadata.get("packing_dependency_groups")):
        raise ValueError("requires independent whole events")
    sources = {}
    citations = {c.memory_id: c.source_event_ids for c in bundle.citations}
    if len(citations) != len(bundle.citations):
        raise ValueError("ambiguous citations")
    for item in sorted(bundle.relevant_memories, key=lambda m: (m.occurred_at, m.id)):
        if (len(item.text) > MAX_SOURCE_WINDOW_CHARS or len(item.id) > 256
                or item.id in sources or item.kind is not MemoryKind.EVENT
                or citations.get(item.id) != (item.id,) or item.metadata.get("excerpt")
                or item.metadata.get("context_only") or not complete_source_metadata_matches(item)
                or ("source_span" in item.metadata and SourceEvidence.from_item(item) is None)):
            raise ValueError("expected uniquely cited complete event")
        sources[item.id] = (len(sources), sha256(item.text.encode()).hexdigest(), item.text)
    return sources


def _union(intervals):
    merged = []
    for index, start, end in sorted(intervals):
        if merged and index == merged[-1][0] and start <= merged[-1][2]:
            _, left, right = merged.pop()
            start, end = left, max(right, end)
        merged.append((index, start, end))
    return tuple(merged)


def minimum_evidence(
    bundle: MemoryBundle, question: str, premises: tuple[Premise, ...], *,
    count_input: Callable[[str], int], input_budget: int, item_limit: int,
    search_limit: int = 1024,
) -> EvidencePacket:
    """Minimize rendered input tokens, then spans, then chronological coordinates.

    Call synchronously on a fresh guarded bundle with a trusted local counter.
    Budget must already exclude reserved output. Send the returned string as-is.
    A stale span invalidates its entire alternative. No partial prompt on failure.
    """
    if type(question) is not str or not question.strip() or len(question) > 8192:
        raise ValueError("invalid question")
    for value, maximum in ((input_budget, 2**31 - 1), (item_limit, 256), (search_limit, 4096)):
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError("invalid evidence limit")
    _bounded(premises, 16)
    sources = _sources(bundle)
    events = tuple(sources.items())
    plans = {()}
    work = 0
    for premise in premises:
        _bounded(premise, 16)
        options = set()
        for option in premise:
            _bounded(option, 16)
            spans = []
            for ref in option:
                if type(ref) is not SourceEvidence or ref.revision is None:
                    raise ValueError("expected revision-bound evidence")
                source = sources.get(ref.source_id)
                if source and source[1] == ref.revision and len(source[2]) == ref.source_chars:
                    spans.append((source[0], ref.span.start, ref.span.end))
            if len(spans) == len(option):
                options.add(_union(spans))
        if not options:
            return EvidencePacket("missing_premise")
        work += len(options) * len(plans)
        if work > search_limit:
            return EvidencePacket("search_limit")
        # Later spans can bridge gaps. Neither span count nor rendered token
        # count is monotone, so only discard identical unions here.
        plans = {_union(plan + option) for plan in plans for option in options}

    best = None
    for plan in sorted(plans):
        if len(plan) > item_limit:
            continue
        evidence = []
        for index, start, end in plan:
            key, (_, revision, text) = events[index]
            evidence.append(dict(id=key, revision=revision, start=start, end=end,
                                 text=text[start:end]))
        prompt = canonical_json(dict(question=question, evidence=evidence))
        tokens = count_input(prompt)
        if type(tokens) is not int or tokens <= 0:
            raise ValueError("invalid rendered input count")
        score = tokens, len(plan), plan
        if tokens <= input_budget and (best is None or score < best[0]):
            best = score, prompt
    if best is None:
        return EvidencePacket("over_budget")
    return EvidencePacket("covered", best[1], best[0][0])
