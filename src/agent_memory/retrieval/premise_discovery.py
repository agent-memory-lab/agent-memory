"""Conservative event proposals. Word overlap does not prove semantic sufficiency."""

import re
from dataclasses import dataclass
from hashlib import sha256

from ..domain import MemoryBundle
from .analyzer import lexical_terms, query_content_anchors
from .coverage_plan import _term_key, coverage_plan, explicit_endpoints
from .evidence import SourceEvidence, SourceSpan
from .joint_packing import requires_context
from .minimum_evidence import Premise, _sources

# These questions need a different source of authority than a ranked event pool.
_EXPLICIT = re.compile(
    r"\b(?:how many|how much time|how long|total|count|all|every|ever|never|none|"
    r"no|without|absence|as of|previously|between|earliest|latest|last time)\b"
    r"|多少次|几次|多久|总共|合计|一共|全部|所有|截至|从未|有没有|是否存在|最后一次|最早|最新",
    re.I,
)
_BOUNDARY = re.compile(r"[。！？]+|[.!?]+(?=\s|$)")
_COORDINATION = re.compile(r"\b(?:and|versus|or)\b|以及|和|与|、", re.I)
_ORIGINAL = re.compile(r"\b(?:original|initial)\b|最初|原定", re.I)
_CHANGE = re.compile(r"\b(?:correct(?:ed|ion)|revised|changed|moved|rescheduled)\b|更正|改为|变更", re.I)
_DATE_WORDS = frozenset((
    "monday tuesday wednesday thursday friday saturday sunday january february march april may "
    "june july august september october november december today yesterday tomorrow"
).split())
_COMMON = _DATE_WORDS.union((d + "s" for d in _DATE_WORDS), (
    "compare tell show please original initial revised corrected correction previously only except "
    "however starting the an this that it she he they we our his her its their my"
).split())


@dataclass(frozen=True, slots=True)
class Discovery:
    status: str
    premises: tuple[Premise, ...] = ()
    nominees: tuple[SourceEvidence, ...] = ()


@dataclass(frozen=True, slots=True)
class _Event:
    whole: SourceEvidence
    text: str
    hits: frozenset[str]
    subjects: frozenset[str]
    groups: frozenset[str]
    names: frozenset[str]


def _names(text):
    return frozenset(w.casefold() for w in re.findall(r"\b[A-Z][A-Za-z0-9]+\b", text)) - _COMMON


def _attribute_request(question):
    """A terse noun query needs a stated value, not just a matching noun modifier."""
    terms = lexical_terms(question)
    if (not question.isascii() or not 2 <= len(terms) <= 5
            or not question.rstrip().endswith("?") or _COORDINATION.search(question)
            or set(terms) - {"s"} != set(query_content_anchors(question))):
        return None
    return re.compile(r"\b" + re.escape(terms[-1]) +
                      r"\s*(?:[:=]|\b(?:is|are|was|were|includes?|contains?|equals?)\b)\s*\w", re.I)


def _nominees(bundle, events):
    """Offer short, single-sentence semantic hits to an optional abstaining selector."""
    meta = bundle.retrieval_metadata
    if meta.get("adaptive_primary") not in ("dense", "hybrid") or meta.get("degraded") is not False:
        return ()
    # Never resolve a change, disconnected qualifier or ambiguous reference by ranking.
    if any(_CHANGE.match(e.text) or (requires_context(e.text) and (e.hits or not e.names))
           for e in events):
        return ()
    ranked = set()
    for item in bundle.relevant_memories:
        if item.metadata.get("excerpt"):
            continue
        for method, rank in item.metadata.get("retrieval_methods", ()):
            if method == "semantic" and type(rank) is int and 1 <= rank <= 4:
                ranked.add(item.id)
    candidates = tuple(e.whole for e in events if e.whole.source_id in ranked
                       and len(e.text) <= 512 and not _BOUNDARY.search(e.text.rstrip(".!?。！？ "))
                       and not requires_context(e.text))
    return candidates if 0 < len(candidates) <= 4 else ()


def _ordered_change(events, anchors):
    prior = False
    for event in events:
        for sentence in _BOUNDARY.split(event.text):
            change = _CHANGE.search(sentence)
            if change:
                return prior and bool(sentence[change.end():].strip(" .:。！"))
            prior |= bool(anchors.intersection(map(_term_key, lexical_terms(sentence))))
    return False


def _parts(text, anchors):
    """Keep original offsets. Never split decimals or join over gaps."""
    spans = []
    start = 0
    for end in (*[m.end() for m in _BOUNDARY.finditer(text)], len(text)):
        part = text[start:end]
        left = start + len(part) - len(part.lstrip())
        if (requires_context(part) or any(c.isdigit() for c in part)
                or any(_term_key(t) in anchors or t in _DATE_WORDS for t in lexical_terms(part))):
            if spans and not text[spans[-1].end:left].strip():
                left = spans.pop().start
            spans.append(SourceSpan(left, end))
        start = end
    return spans


def _alternatives(event, anchors):
    whole = event.whole
    spans = _parts(event.text, anchors)
    if not 0 < len(spans) <= 16 or spans == [whole.span]:
        return ((whole,),)
    return ((whole,), tuple(SourceEvidence(whole.source_id, whole.revision, whole.source_chars, span)
                            for span in spans))


def discover_premises(question: str, bundle: MemoryBundle, *, allow_semantic=False) -> Discovery:
    """Use only the question and authorized events. Never substitute required sources."""
    if not question.strip() or len(question) > 4096 or _EXPLICIT.search(question):
        return Discovery("needs_explicit_premises")
    versions = bool(_ORIGINAL.search(question) and _CHANGE.search(question))
    topic = _CHANGE.sub("", _ORIGINAL.sub("", question)) if versions else question
    plan = coverage_plan(topic, (), (topic,) if versions else explicit_endpoints(topic))
    if not plan.groups:
        plan = coverage_plan(topic, (), (topic,))
    anchors = set().union(*(group.anchors for group in plan.groups))
    if not anchors or any(not group.anchors for group in plan.groups):
        return Discovery("needs_explicit_premises")

    names = _names(topic).intersection(query_content_anchors(topic))
    sources, events = _sources(bundle)
    direct, others = [], []
    for key, revision, offset, text in events:
        size = sources[key][1]
        if offset or size != len(text) or sha256(text.encode()).hexdigest() != revision:
            return Discovery("incomplete_source")
        words = set(lexical_terms(text))
        whole = SourceEvidence(key, revision, size, SourceSpan(0, size))
        hits = frozenset(_term_key(t) for t in words) & anchors
        event = _Event(whole, text, hits, names & words, plan.matches(words), _names(text))
        matched = event.subjects if names else event.groups
        (direct if matched else others).append(event)

    field = _attribute_request(question)
    if field:
        asserted = [event for event in direct if any(
            field.search(part) and anchors.issubset(map(_term_key, lexical_terms(part)))
            for part in _BOUNDARY.split(event.text)
        )]
        if not asserted:
            # Never relax additional named subjects or quoted literals to similarity.
            simple = not _names(question[1:]) and not re.search(r'["“”]|\d', question)
            nominees = _nominees(bundle, direct + others) if allow_semantic and simple else ()
            return Discovery("missing_premise", nominees=nominees)
        direct = [e for e in direct if e in asserted or requires_context(e.text)]

    if len(names) == 1 and not _COORDINATION.search(question) and len(plan.groups) == 1:
        # Prefer the more specific facet only for a single topic. Retain ties,
        # qualifications and changes, even if the older assertion ranks higher.
        direct = [e for e in direct if requires_context(e.text) or not any(
            e.subjects == other.subjects and e.hits < other.hits and other.groups
            for other in direct
        )]
    covered = set().union(*(e.groups for e in direct))
    remaining = {g.id for g in plan.groups} - covered
    links = set().union(*(e.names for e in direct)) - names
    # One named hop only. Never bridge through a day, month or a newly added event.
    linked = []
    for e in others:
        shared = links & e.names
        if remaining & e.groups and len(shared) == 1:
            linked.append(e)
            anchors.update(map(_term_key, shared))
        elif requires_context(e.text) and (not e.names or shared or _CHANGE.match(e.text)):
            return Discovery("ambiguous_context")
    required = direct + linked
    if (not required or names != set().union(*(e.subjects for e in direct))
            or remaining - set().union(*(e.groups for e in linked))):
        return Discovery("missing_premise")
    if versions and not _ordered_change(required, anchors):
        return Discovery("missing_premise")
    if len(required) > 16:
        return Discovery("search_limit")
    anchors.update(map(_term_key, names))
    return Discovery("discovered", tuple(_alternatives(e, anchors) for e in required))
