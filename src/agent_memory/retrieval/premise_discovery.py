"""Conservative event proposals. Word overlap does not prove semantic sufficiency."""

import re
from dataclasses import dataclass, replace
from hashlib import sha256

from ..domain import MemoryBundle
from .analyzer import lexical_terms, query_content_anchors
from .coverage_plan import _term_key, coverage_plan, explicit_endpoints
from .evidence import SourceEvidence, SourceSpan
from .joint_packing import requires_context
from .minimum_evidence import EvidencePacket, Premise, _sources, minimum_evidence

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
_DATE_TERMS = _DATE_WORDS.union(d + "s" for d in _DATE_WORDS)
_COMMON = _DATE_TERMS.union((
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


_COVERAGE = re.compile(
    r"(?:my|our|the|this) (?:[a-z]+ ){0,3}(?:insurance|warranty|policy|plan|contract) "
    r"(?:covers|includes) (?:[a-z]+ ){1,4}only[.]?", re.I,
)
_TIME_OR_ACCESS = re.compile(
    r"\b(?:hours?|time|dates?|days?|week\w*|month\w*|years?|mornings?|afternoons?|evenings?|"
    r"nights?|noons?|holidays?|appointments?|access|entry|visits?|bookings?|admission|"
    r"reservations?|scheduling|and|or|it|them|these|those)\b", re.I,
)


def _separate_coverage(event, terms):
    """A standalone benefits restriction cannot establish an event's schedule."""
    if (len(terms) < 3 or terms[-1] not in ("date", "time")
            or not _COVERAGE.fullmatch(event.text.strip()) or _TIME_OR_ACCESS.search(event.text)):
        return False
    words = lexical_terms(event.text)
    return (not set(words).intersection(_DATE_TERMS)
            and not requires_context(re.sub(r"\bonly\b", "", event.text, flags=re.I))
            and not event.hits.intersection(map(_term_key, terms[-2:])))


def _nominees(bundle, events, terms):
    """Offer short, single-sentence semantic hits to an optional abstaining selector."""
    meta = bundle.retrieval_metadata
    if meta.get("adaptive_primary") not in ("dense", "hybrid") or meta.get("degraded") is not False:
        return ()
    # Never resolve a change, disconnected qualifier or ambiguous reference by ranking.
    if any(_CHANGE.match(e.text) or (requires_context(e.text) and (e.hits or not e.names)
                                    and not _separate_coverage(e, terms)) for e in events):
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
                       and not requires_context(e.text)
                       and not (not e.hits and re.match(r"^[A-Z][a-z]+['’]s\s", e.text)))
    return candidates if 0 < len(candidates) <= 4 else ()


def _ordered_change(events, anchors, names):
    """Require the same requested subject/facet before a change.

    A detached date correction normally needs an adjacent matching sentence.
    A source-scoped explicit collective correction can also refer to a unique
    earlier plural, dated assertion if intervening sentences introduce no
    competing subject, plural referent or temporal/qualifying context.
    These are conservative lexical proposals, not semantic proof.
    """
    subjects = {_term_key(name) for name in names}
    temporal = {_term_key(word) for word in ("date", "dates", "time", "times", "日期", "时间")}
    facets = anchors - subjects - temporal

    def plural(word):
        return word.isascii() and len(word) > 3 and word.endswith("s") and not word.endswith("ss")

    def date_tail(tail):
        words = lexical_terms(tail)
        return bool(words) and all(word in _DATE_TERMS or word.isdigit()
                                   or word in ("now", "on", "at", "to", "is", "was", "am", "pm")
                                   for word in words)

    prior = False
    for event in events:
        preceding = collective = False
        linked_count = 0
        for sentence in _BOUNDARY.split(event.text):
            if not sentence.strip():
                continue
            words = lexical_terms(sentence)
            terms = set(map(_term_key, words))
            linked = subjects <= terms and bool(terms & (facets or anchors))
            change = _CHANGE.search(sentence)
            if change:
                tail = sentence[change.end():].strip(" .:。！")
                detached = (preceding and _DEPENDENT.match(sentence.strip())
                            and not _names(sentence) and date_tail(tail))
                scoped = re.fullmatch(
                    r"correction\s*:\s*all\s+(?:moved|rescheduled|changed|revised)\b\s*(.+)",
                    sentence.strip(), flags=re.I,
                )
                collective_change = (collective and scoped and not _names(sentence)
                                     and date_tail(scoped.group(1)))
                if linked or detached or collective_change:
                    return prior and bool(tail)
                preceding = collective = False
                continue
            if linked:
                linked_count += 1
                collective = (linked_count == 1 and bool(subjects)
                              and any(plural(word) and _term_key(word) in facets for word in words)
                              and any(word in _DATE_TERMS or word.isdigit() for word in words))
            elif collective and (
                _names(sentence) or requires_context(sentence)
                or any(word in _DATE_TERMS or word.isdigit() for word in words)
                or any(plural(word) for word in query_content_anchors(sentence))
                or any(match.group().casefold() not in ("and", "or", "it", "them", "these", "those")
                       for match in _TIME_OR_ACCESS.finditer(sentence))
                or any(word.startswith(("schedul", "timetable")) for word in words)
            ):
                collective = False
            prior |= linked
            preceding = linked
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


def _alternatives(whole, text, anchors):
    spans = _parts(text, anchors)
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
            nominees = (_nominees(bundle, direct + others, query_content_anchors(question))
                        if allow_semantic and simple else ())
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
    if versions:
        # Direct and linked buckets are not necessarily in source order.
        position = {key: i for i, (key, _, _, _) in enumerate(events)}
        ordered = sorted(required, key=lambda e: position[e.whole.source_id])
        if not _ordered_change(ordered, anchors, names):
            return Discovery("missing_premise")
    if len(required) > 16:
        return Discovery("search_limit")
    anchors.update(map(_term_key, names))
    return Discovery("discovered", tuple(_alternatives(e.whole, e.text, anchors) for e in required))


_QUALIFIED = re.compile(
    r"\b(?:not|no longer|never|except|unless|cancelled|canceled|prohibited|instead)\b|[’']t\b|更正|取消|禁止|撤销|除外|不再",
    re.I,
)


def _update_interval(item, terms):
    """One original interval enclosing linked changes and attached qualifications."""
    text = item.text
    ends = [0, *(m.end() for m in _BOUNDARY.finditer(text))]
    if ends[-1] != len(text):
        ends.append(len(text))
    parts = [text[i:j] for i, j in zip(ends, ends[1:])]
    linked = [i for i, part in enumerate(parts)
              if (_CHANGE.search(part) or _QUALIFIED.search(part))
              and terms.intersection(map(_term_key, lexical_terms(part)))]
    if not linked:
        return None
    first, last = linked[0], linked[-1]
    # A detached change cannot be read without its antecedent.
    while first and (_DEPENDENT.match(parts[first].strip()) or requires_context(parts[first - 1])):
        first -= 1
    while last + 1 < len(parts) and requires_context(parts[last + 1]):
        last += 1
    start = ends[first] + len(parts[first]) - len(parts[first].lstrip())
    return replace(SourceEvidence.from_quote(item.id, text), span=SourceSpan(start, ends[last + 1]))


_DEPENDENT = re.compile(
    r"^(?:(?:user|assistant):\s*)?(?:correction\b|except\b|unless\b|instead\b|更正|例外|除非|改为)", re.I,
)


def focused_premises(question, bundle):
    """A research proposal for direct questions, without a claim of completeness."""
    _sources(bundle)
    rows = bundle.relevant_memories
    terms = {_term_key(t) for t in query_content_anchors(question)}
    if (not terms or _EXPLICIT.search(question) or _COORDINATION.search(question)
            or any(m.metadata.get("excerpt") for m in rows)):
        return Discovery("needs_explicit_premises")
    if any(_DEPENDENT.match(m.text.strip()) for m in rows):
        return Discovery("ambiguous_context")
    required = tuple(m for i, m in enumerate(rows) if i == 0 or _update_interval(m, terms))
    if not required or not terms.intersection(map(_term_key, lexical_terms(required[0].text))):
        return Discovery("missing_premise")
    if len(required) > 8:
        return Discovery("search_limit")
    return Discovery("discovered", tuple(
        _alternatives(SourceEvidence.from_quote(m.id, m.text), m.text, terms)
        for m in required
    ))


def _context_interval(item, terms):
    """Keep a contiguous original interval including all detected qualifications."""
    ref = SourceEvidence.from_quote(item.id, item.text)
    parts = _parts(item.text, terms)
    if not parts:
        return ref
    return replace(ref, span=SourceSpan(parts[0].start, parts[-1].end))


def ranked_evidence(question, bundle, *, count_input, input_budget, item_limit, diagnostics=None):
    """Preserve feasible whole turns; optional diagnostics contain only IDs and counts.

    Diagnostics do not change selection, authorize delivery or establish sufficiency.
    """
    def record(**values):
        if diagnostics is not None:
            diagnostics.update(values)

    record(branch="ordinary_fill", dependent_ids=[], initial_ids=[], update_ids=[],
           mandatory_ids=[], mandatory_status=None, mandatory_tokens=None)
    if type(item_limit) is not int or not 1 <= item_limit <= 16:
        raise ValueError("invalid evidence item limit")
    _sources(bundle)
    rows = bundle.relevant_memories
    if not rows:
        record(branch="empty_pool")
        return EvidencePacket("empty_pool")
    if any(m.metadata.get("excerpt") for m in rows):
        record(branch="incomplete_source")
        return EvidencePacket("incomplete_source")
    terms = {_term_key(t) for t in query_content_anchors(question)}
    multiple = _EXPLICIT.search(question) or _COORDINATION.search(question)

    def pack(selected, *, mandatory=False):
        measured = None

        def count(prompt):
            nonlocal measured
            measured = count_input(prompt)
            return measured

        packet = minimum_evidence(bundle, question, ((tuple(selected.values()),),),
                                  count_input=count if mandatory and diagnostics is not None else count_input,
                                  input_budget=input_budget, item_limit=item_limit)
        if mandatory:
            record(mandatory_ids=list(selected), mandatory_status=packet.status,
                   mandatory_tokens=measured)
        return packet

    def fill(refs, best=None):
        covered = set()
        for rank, m in enumerate(rows):
            if m.id not in refs and len(refs) == item_limit:
                continue
            words = set(lexical_terms(m.text))
            hits = terms.intersection(map(_term_key, words))
            if (m.id not in refs and rank >= 2 and len(refs) >= 2 and not multiple
                    and not hits - covered and not requires_context(m.text)
                    and not any(c.isdigit() for c in m.text) and not _DATE_WORDS.intersection(words)):
                continue
            whole = SourceEvidence.from_quote(m.id, m.text)
            if refs.get(m.id) != whole:
                trial = {**refs, m.id: whole}
                packet = pack(trial)
                if packet.status == "covered":
                    refs, best = trial, packet
            if m.id in refs:
                covered.update(hits)
        return refs, best

    dependent = [m.id for m in rows if _DEPENDENT.match(m.text.strip())]
    if dependent:
        record(branch="dependent_all", dependent_ids=dependent,
               mandatory_ids=[m.id for m in rows])
        if len(rows) > item_limit:
            record(mandatory_status="item_limit")
            return EvidencePacket("over_budget")
        best = pack({m.id: SourceEvidence.from_quote(m.id, m.text) for m in rows}, mandatory=True)
        return replace(best, status="partial") if best.status == "covered" else best

    # Keep the original whole-turn plan whenever no change is missing.
    full, best = fill({})
    updates = {m.id: ref for m in rows if (ref := _update_interval(m, terms))}
    record(initial_ids=list(full), update_ids=list(updates))
    if updates.keys() - full.keys():
        record(branch="mandatory_update")
        # Reserve the first admissible hit and every amendment. Replace
        # optional material only if the entire required group can fit.
        primary = next((m for m in rows if m.id in full), rows[0])
        anchor = _context_interval(primary, terms)
        if primary.id in updates:
            linked = updates[primary.id].span
            anchor = replace(anchor, span=SourceSpan(min(anchor.span.start, linked.start),
                                                     max(anchor.span.end, linked.end)))
        reserved = {**updates, primary.id: anchor}
        record(mandatory_ids=list(reserved))
        if len(reserved) > item_limit:
            record(mandatory_status="item_limit")
            return EvidencePacket("over_budget")
        best = pack(reserved, mandatory=True)
        if best.status != "covered":
            return best
        _, best = fill(reserved, best)
    return replace(best, status="partial") if best is not None else EvidencePacket("over_budget")
