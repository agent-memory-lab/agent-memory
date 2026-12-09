"""Conservative, request-only allocation hints for explicit coordinated topics."""
from collections import Counter
from dataclasses import dataclass
import re

from .analyzer import lexical_terms, query_content_anchors
from .candidate_identity import citation_proof, source_ids

POLICY = "requirement-passage-coverage/2"
MAX_GROUPS = 4
_QUOTED = re.compile(r'''"[^"\n]*"|“[^”\n]*”|‘[^’\n]*’|(?<!\w)'[^'\n]+'(?!\w)''')
_SEPARATOR = re.compile(r"\band\b|\bversus\b|\bvs\b|以及|与|、|[,，;；]", re.IGNORECASE)
_DETERMINER = re.compile(r"\b(?:a|an|the|my|our|your)\s+", re.IGNORECASE)
_DEPENDENT = re.compile(r"^(?:its|their|his|her|it|them|the\s+same)\b|^(?:其|它的|他们的)", re.IGNORECASE)
_PAIR = re.compile(
    r"\bbetween\s+(.+?)\s+and\s+(.+)|\bcompare\s+(.+?)\s+(?:and|with|to|versus)\s+(.+)"
    r"|\bfrom\s+(?P<from_event>.+?)\s+to\s+(.+)|从(?P<chinese_from>.+?)(?:到|至)(.+)",
    re.IGNORECASE,
)
_INTERVAL = re.compile(r"\b(?:how long|how many|time|days?|weeks?|months?|years?|duration)\b|多久|相隔|几天|多少", re.I)
_DURATION = re.compile(
    r"\b(?:how (?:much time|long|many (?:hours?|days?|weeks?|months?|years?))|time (?:gap|elapsed))\b"
    r"|相隔|间隔|多久|多少[天周年月]|几[天周年月]", re.I,
)
_EVENT_LINK = re.compile(r"\b(?:by the time|when|before|after|since|until)\b|的时候|之时|时[，,]|之后|之前", re.I)
_REFERENCE_EVENT = re.compile(r"\b(?:by the time|when)\b|的时候|之时|时[，,]", re.I)
_LEADING_DURATION = re.compile(
    r"^\s*how (?:long|much time|many (?:hours?|days?|weeks?|months?|years?))\s+"
    r"(?:(?:ago|later|earlier|apart|elapsed|passed)\s+)?"
    r"(?:(?:did|does|do|had|has|have|was|were)\s+)?", re.I,
)
_COORDINATED = re.compile(
    r"\b(?:combined|in total|altogether|respectively|both|which (?:came|happened) first)\b"
    r"|分别|一共|合计|总共|哪个先", re.I,
)
_TWO_TOPICS = re.compile(r"\s+\b(?:and|or|versus)\b\s+|以及|和|与", re.I)
_SUBJECT = re.compile(r"^(?:I|we)\s+|^(?:当|距离|距|我在|我)", re.I)
_TRAILING_DURATION = re.compile(r"(?:已经)?(?:过去了?|相隔|间隔)?(?:多久|多少[天周年月]|几[天周年月])(?:了)?$")
_RELATIVE_DATE = re.compile(r"(?:today|yesterday|tomorrow|(?:last|next|this) (?:week|month|year)|今天|昨天|明天)", re.I)
_MONTH = re.compile(r"(?:january|february|march|april|may|june|july|august|september|october|november|december)(?: \d{4})?", re.I)
_QUESTION_WORDS = frozenset("ago later earlier apart older younger days weeks months years hours long time elapsed passed total both combined respectively".split())


def _term_key(term):
    """Light inflection matching for evidence hints only, never for the persisted index."""
    if term.isascii() and term.isalpha() and len(term) > 4:
        if term.endswith(("ied", "ies")):
            return term[:-3] + "y"
        if term.endswith("ing") and len(term) > 5:
            term = term[:-3]
        elif term.endswith("ed") and len(term) > 5:
            term = term[:-2]
        elif term.endswith("s") and not term.endswith(("ss", "us")):
            term = term[:-1]
        return term.removesuffix("e") if len(term) > 4 else term
    return term


@dataclass(frozen=True, slots=True)
class CoverageGroup:
    id: str
    anchors: frozenset[str]
    minimum: int = 1


@dataclass(frozen=True, slots=True)
class CoveragePlan:
    groups: tuple[CoverageGroup, ...] = ()

    def matches(self, terms):
        keys = {_term_key(term) for term in terms}
        return frozenset(g.id for g in self.groups if len(g.anchors.intersection(keys)) >= g.minimum)

    def metadata(self, values):
        witnesses = {group.id: [] for group in self.groups}
        for value in values:
            sources = source_ids(value)
            if sources:
                for group_id in self.matches(set(lexical_terms(value.text))):
                    witnesses[group_id].append(citation_proof(value, sources))
        covered = {key for key, proofs in witnesses.items() if proofs}
        return {"policy": POLICY, "status": "not_applicable" if not self.groups else
                "lexically_covered" if len(covered) == len(self.groups) else "partial",
                "groups": tuple({"id": group.id, "anchors": tuple(sorted(group.anchors)),
                                 "minimum": group.minimum, "covered": group.id in covered,
                                 "evidence": tuple(witnesses[group.id])}
                                for group in self.groups),
                "covered_groups": len(covered), "group_count": len(self.groups),
                "answer_completeness_verified": False, "world_negative": False}


def refresh_coverage_metadata(metadata, values):
    """Rebuild citations from surviving text, including receipts from the earlier policy."""
    groups = []
    for group in metadata["groups"]:
        anchors = group["anchors"]
        if metadata.get("policy") != POLICY:
            anchors = map(_term_key, anchors)
        groups.append(CoverageGroup(group["id"], frozenset(anchors), group.get("minimum", 1)))
    return CoveragePlan(tuple(groups)).metadata(values)


def _mask_nested(text):
    masked = list(text)
    for match in _QUOTED.finditer(text):
        masked[match.start():match.end()] = "_" * (match.end()-match.start())
    depth = 0
    for index, char in enumerate(masked):
        if char in "([（":
            depth += 1
        if depth:
            masked[index] = "_"
        if char in ")]）":
            depth = max(0, depth-1)
    return "".join(masked)


def explicit_endpoints(text):
    """Find two independently searchable endpoints without inventing time coordinates."""
    if not text or len(text) > 4096:
        return ()
    masked = _mask_nested(text)
    match = _PAIR.search(masked)
    if match:
        if (match["from_event"] or match["chinese_from"]) and not _INTERVAL.search(masked):
            return ()
        endpoints = [text[a:b] for a, b in match.regs[1:] if a >= 0]
    elif _DURATION.search(masked) and (link := _EVENT_LINK.search(masked)):
        endpoints = [text[:link.start()], text[link.end():]]
        endpoints[0] = _LEADING_DURATION.sub("", endpoints[0])
        if not endpoints[0].strip():
            rest = masked[link.end():]
            boundary = re.search(r",\s*(?=how\b)|\s+(?:did|does|had|was|were)\s+(?=\w)", rest, re.I)
            if not boundary:
                return ()
            offset = link.end()
            endpoints = [text[offset:offset + boundary.start()],
                         _LEADING_DURATION.sub("", text[offset + boundary.end():])]
    elif (_COORDINATED.search(masked) or _DURATION.search(masked)) and (link := _TWO_TOPICS.search(masked)):
        if _TWO_TOPICS.search(masked, link.end()) or re.search(r"[,，、]", masked[:link.start()].rstrip(" ,，")):
            return ()
        endpoints = [text[:link.start()], text[link.end():]]
    else:
        return ()
    endpoints = tuple(_SUBJECT.sub("", _TRAILING_DURATION.sub("", value.strip(" \n\t.,?!。，？！")))
                      .strip() for value in endpoints)
    terms = [set(query_content_anchors(value)) - _QUESTION_WORDS for value in endpoints]
    if (any(not value or len(value.encode()) > 2048 or _DEPENDENT.match(value) or _RELATIVE_DATE.fullmatch(value) or _MONTH.fullmatch(value)
            for value in endpoints) or not (terms[0] - terms[1] and terms[1] - terms[0])):
        return ()
    return endpoints


def question_time_reference(text):
    """Expose the named reference event for a relative duration using only question text."""
    if not text or len(text) > 4096:
        return {}
    masked = _mask_nested(text)
    link = _REFERENCE_EVENT.search(masked)
    if link is None or not _DURATION.search(masked) or _PAIR.search(masked):
        return {}
    # Only interpret the connective that split these operands. A nested comparison
    # can contain 'when' without using that clause as the outer reference event.
    first_link = _EVENT_LINK.search(masked)
    if first_link is None or first_link.span() != link.span():
        return {}
    endpoints = explicit_endpoints(text)
    if not endpoints:
        return {}
    reference_first = not masked[:link.start()].strip() or not link.group().isascii()
    reference, event = endpoints if reference_first else endpoints[::-1]
    return {"time_reference": {
        "reference_event": reference, "other_event": event,
        "instruction": "Use the date of the reference event as the time origin. Establish both event dates from the cited records.",
    }}


def coverage_plan(text, candidates, requirements=()):
    """Use host requirements, or split explicit unquoted coordination into lexical needs."""
    if not text or len(text) > 4096:
        return CoveragePlan()
    clauses, start = [], 0
    for match in _SEPARATOR.finditer(_mask_nested(text)):
        clauses.append(text[start:match.start()].strip())
        start = match.end()
    clauses.append(text[start:].strip(" .?？"))
    clauses = [clause for clause in clauses if clause]
    if requirements:
        clauses = [r if isinstance(r, str) else r.search_text for r in requirements]
        ids = [f"clause:{i}" if isinstance(r, str) else r.id for i, r in enumerate(requirements)]
    elif 2 <= len(clauses) <= MAX_GROUPS and not any(_DEPENDENT.match(c) for c in clauses[1:]):
        ids = [f"clause:{index}" for index in range(len(clauses))]
    else:
        return CoveragePlan()
    terms = []
    for clause in clauses:
        protected = [(m.start(), m.end()) for m in _QUOTED.finditer(clause)]
        determiners = [m for m in _DETERMINER.finditer(clause)
                       if not any(a <= m.start() < b for a, b in protected)]
        phrase = clause[determiners[-1].end():] if determiners and not requirements else clause
        words = set(query_content_anchors(phrase)) - _QUESTION_WORDS
        # Han bigrams retain more identity than isolated characters whenever available.
        if requirements and any(not word.isascii() and len(word) > 1 for word in words):
            words = {word for word in words if word.isascii() or len(word) > 1}
        terms.append({_term_key(word) for word in words})
    if not requirements and any(not group for group in terms):
        return CoveragePlan()
    memberships = Counter(term for group in terms for term in group)
    frequencies = Counter() if requirements else Counter(
        term for item in candidates if item.metadata.get("context_only") is not True
        for term in {_term_key(word) for word in lexical_terms(item.text)})
    groups = []
    for index, words in enumerate(terms):
        unique = {term for term in words if memberships[term] == 1}
        if not unique and not requirements:
            return CoveragePlan()
        unique = unique or words
        if requirements:
            groups.append(CoverageGroup(ids[index], frozenset(unique), min(2, len(unique)) or 1))
            continue
        observed = {term for term in unique if frequencies[term]}
        minimum = min((frequencies[term] for term in observed), default=0)
        anchors = {term for term in observed if frequencies[term] == minimum} or unique
        groups.append(CoverageGroup(ids[index], frozenset(anchors)))
    return CoveragePlan(tuple(groups))
