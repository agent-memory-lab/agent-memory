"""Request-local, exact selection of host-declared alternatives after delivery.

Each premise requires one complete alternative. Every span in that alternative
is mandatory, including any qualifications. No independent truth inference.
"""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256

from ..domain import MemoryBundle, MemoryKind, MemoryQuery, canonical_json
from .delivery_guard import (
    delivery_evidence_key, require_validated_delivery, snapshot_delivery_bundle,
)
from .evidence_research_contracts import FinalizedEvidence
from .evidence import (
    MAX_SOURCE_WINDOW_CHARS, SourceEvidence, SourceSpan, complete_source_metadata_matches,
)

Alternative = tuple[SourceEvidence, ...]
Premise = tuple[Alternative, ...]


@dataclass(frozen=True, slots=True)
class EvidencePacket:
    status: str
    prompt: str | None = None
    input_tokens: int | None = None
    citations: tuple[SourceEvidence, ...] = ()


@dataclass(frozen=True, slots=True)
class EvidenceAnswer:
    """A reader proposal with host-supplied context references, not verified truth."""

    status: str
    answer: str | None = None
    citations: tuple[SourceEvidence, ...] = ()
    model_calls: int = 0
    counted_input: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    reader_answer: str | None = None
    answer_source: str | None = None
    premise_source: str = "declared"
    # Existing usage fields describe the final Reader. The selector has its own route.
    selector_calls: int = 0
    selector_counted_input: int | None = None
    selector_input_tokens: int | None = None
    selector_output_tokens: int | None = None
    # Unverified model-declared support; citations still records every input span.
    reader_citations: tuple[SourceEvidence, ...] = ()

    @property
    def total_model_calls(self):
        return self.model_calls + self.selector_calls


def _bounded(values, limit):
    if type(values) is not tuple or not 1 <= len(values) <= limit:
        raise ValueError("invalid evidence alternatives")


def _sources(bundle):
    require_validated_delivery(bundle)
    if (bundle.current_state or bundle.episodes or bundle.procedures
            or bundle.retrieval_metadata.get("packing_dependency_groups")):
        raise ValueError("requires independent events")
    if (len(bundle.relevant_memories) > 256
            or any(c.source_event_ids != (c.memory_id,) for c in bundle.citations)
            or Counter(c.memory_id for c in bundle.citations)
            != Counter(m.id for m in bundle.relevant_memories)):
        raise ValueError("ambiguous citations")
    grouped = {}
    for item in sorted(bundle.relevant_memories, key=lambda m: (m.occurred_at, m.id)):
        meta = item.metadata
        if (len(item.text) > MAX_SOURCE_WINDOW_CHARS or len(item.id) > 256
                or item.kind is not MemoryKind.EVENT or meta.get("context_only")):
            raise ValueError("expected cited event")
        if meta.get("excerpt"):
            proof = SourceEvidence.for_stored_event(item)
            if (proof is None or not proof.indexed_identity(meta)
                    or tuple(meta.get("source_event_ids", ())) != (item.id,)):
                raise ValueError("unbound event window")
            revision, size, offset = proof.revision, proof.source_chars, proof.span.start
        else:
            if (not complete_source_metadata_matches(item)
                    or ("source_span" in meta and SourceEvidence.from_item(item) is None)):
                raise ValueError("invalid whole event")
            revision, size, offset = sha256(item.text.encode()).hexdigest(), len(item.text), 0
        identity = revision, size, item.occurred_at, bool(meta.get("excerpt"))
        prior, windows = grouped.setdefault(item.id, (identity, []))
        if prior != identity or (windows and not meta.get("excerpt")):
            raise ValueError("inconsistent source windows")
        windows.append((offset, item.text))

    # Only allocate bytes actually delivered. A source can be much larger than
    # its windows. Give each disconnected run its own index to preserve gaps.
    events, sources = [], {}
    for key, ((revision, size, _, _), windows) in grouped.items():
        runs = []
        for start, text in sorted(windows):
            if not runs or start > runs[-1][0] + len(runs[-1][1]):
                runs.append((start, text))
                continue
            left, previous = runs[-1]
            overlap = previous[start - left:start - left + len(text)]
            if not text.startswith(overlap):
                raise ValueError("conflicting window text")
            runs[-1] = left, previous + text[len(overlap):]
        sources[key] = revision, size, range(len(events), len(events) + len(runs))
        events.extend((key, revision, start, text) for start, text in runs)
    return sources, events


def _finalized_sources(finalized):
    """Read only complete events from the current host input guard.

    A FinalizedEvidence value is not a portable authorization token. This
    helper must run synchronously inside the trusted research Reader on the
    fresh guard result; the research loop still owns the final delivery guard.
    """
    if (type(finalized) is not FinalizedEvidence
            or type(finalized.bundles) is not tuple
            or not 1 <= len(finalized.bundles) <= 16
            or finalized.valid_receipts != ()):
        raise ValueError("invalid finalized evidence inventory")
    whole = {}
    for bundle in finalized.bundles:
        if type(bundle) is not MemoryBundle:
            raise ValueError("expected original guarded bundle")
        # Retain all original single-bundle checks. The first multi-wave
        # version deliberately excludes excerpts and closed-set receipts.
        sources, events = _sources(bundle)
        for item in bundle.relevant_memories:
            if item.metadata.get("excerpt"):
                raise ValueError("multi-wave selection requires whole events")
            key = delivery_evidence_key(item)
            if key is None:
                raise ValueError("unbound source")
            revision, size, indices = sources[item.id]
            index, = indices
            event = events[index]
            identity = (key, item.occurred_at, revision, size, event)
            if item.id in whole and whole[item.id] != identity:
                raise ValueError("conflicting repeated source")
            whole[item.id] = identity
            if len(whole) > 256:
                raise ValueError("unbounded finalized evidence inventory")
    events, sources = [], {}
    for source_id, (_, _, revision, size, event) in sorted(
        whole.items(), key=lambda row: (row[1][1], row[0])
    ):
        sources[source_id] = revision, size, range(len(events), len(events) + 1)
        events.append(event)
    return sources, events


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
    search_limit: int = 1024, fits_output: Callable[[str], bool] | None = None,
) -> EvidencePacket:
    """Minimize rendered input tokens, then spans, then chronological coordinates.

    Call synchronously on a fresh guarded bundle with a trusted local counter.
    Budget must already exclude reserved output. Send the returned string as-is.
    A stale span invalidates its entire alternative. No partial prompt on failure.
    """
    return _minimum_evidence(
        lambda: _sources(bundle), question, premises, count_input=count_input,
        input_budget=input_budget, item_limit=item_limit, search_limit=search_limit,
        fits_output=fits_output,
    )


def minimum_finalized_evidence(
    finalized: FinalizedEvidence, question: str, premises: tuple[Premise, ...], *,
    count_input: Callable[[str], int], input_budget: int, item_limit: int,
    search_limit: int = 1024, fits_output: Callable[[str], bool] | None = None,
) -> EvidencePacket:
    """Opt-in host-only selection from one fresh research input guard result.

    Do not construct a combined MemoryBundle or pass in a model-supplied view.
    Selection does not verify entailment or replace final authorization.
    """
    return _minimum_evidence(
        lambda: _finalized_sources(finalized), question, premises,
        count_input=count_input, input_budget=input_budget, item_limit=item_limit,
        search_limit=search_limit, fits_output=fits_output,
    )


def _minimum_evidence(
    inventory, question, premises, *, count_input, input_budget, item_limit,
    search_limit, fits_output,
):
    if type(question) is not str or not question.strip() or len(question) > 8192:
        raise ValueError("invalid question")
    for value, maximum in ((input_budget, 2**31 - 1), (item_limit, 256), (search_limit, 4096)):
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError("invalid evidence limit")
    _bounded(premises, 16)
    sources, events = inventory()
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
                if source and source[:2] == (ref.revision, ref.source_chars):
                    for index in source[2]:
                        _, _, offset, text = events[index]
                        if offset <= ref.span.start and ref.span.end <= offset + len(text):
                            spans.append((index, ref.span.start, ref.span.end))
                            break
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
    output_blocked = False
    for plan in sorted(plans):
        if len(plan) > item_limit:
            continue
        evidence = []
        for index, start, end in plan:
            key, revision, offset, text = events[index]
            evidence.append(dict(id=key, revision=revision, start=start, end=end,
                                 text=text[start - offset:end - offset]))
        prompt = canonical_json(dict(question=question, evidence=evidence))
        tokens = count_input(prompt)
        if type(tokens) is not int or tokens <= 0:
            raise ValueError("invalid rendered input count")
        score = tokens, len(plan), plan
        if tokens <= input_budget and (best is None or score < best[0]):
            if fits_output is not None and fits_output(prompt) is not True:
                output_blocked = True
                continue
            best = score, prompt
    if best is None:
        return EvidencePacket("output_budget" if output_blocked else "over_budget")
    (tokens, _, plan), prompt = best
    citations = tuple(
        SourceEvidence(events[i][0], events[i][1], sources[events[i][0]][1], SourceSpan(a, b))
        for i, a, b in plan
    )
    return EvidencePacket("covered", prompt, tokens, citations)


async def guarded_minimum_evidence(
    repository, query: MemoryQuery, bundle: MemoryBundle, premises: tuple[Premise, ...],
    **limits,
) -> EvidencePacket:
    """Recheck the entire snapshot after local counting, immediately before handoff."""
    if query.valid_at is not None or query.known_at is not None:
        raise ValueError("requires a current query")
    snapshot = snapshot_delivery_bundle(bundle)
    packet = minimum_evidence(snapshot, query.text, premises, **limits)
    if packet.status != "covered":
        return packet
    if not await still_available(repository.guard_retrieval_delivery, query, snapshot):
        return EvidencePacket("delivery_changed")
    return packet


async def still_available(guard, query, snapshot):
    fresh = await guard(query, snapshot)
    require_validated_delivery(fresh)
    return (fresh.relevant_memories == snapshot.relevant_memories
            and fresh.citations == snapshot.citations)
