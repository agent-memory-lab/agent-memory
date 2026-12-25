"""Offline proposal for a host-defined personal report source domain.

Never edits a locked packet. The native plan here is an unapproved candidate,
not a host obligation. Every independently required interval survives. Only
the host can declare that advice from an assistant is not firsthand evidence.
A fit is a proposal for review, not proof of an answer or exhaustive recall.
"""

import re
from itertools import product

from .v8_fragment_packet import Fragment, Source, _checked
from .v8_locked_refill import locked_refill

_PERSONAL = re.compile(r"\bI\b", re.I)
_SHARED = re.compile(r"\b(?:recommend|advice|decided|conversation|we|you said|you told)\b", re.I)
_CHANGE = re.compile(
    r"\b(?:correct(?:ion|ed)|instead of|no longer|except|unless|retract(?:ed)?|"
    r"revised|rescheduled|cancelled|canceled|replaced|was wrong|wrong about|"
    r"you (?:said|mentioned|told|did not|never|didn't))\b|更正|撤回|改为|例外",
    re.I,
)


def firsthand_plan(
    question, date, native, live, render, count, *, personal=False, required=(), cap=256
):
    """Bounded search over at most 2**8 plans. Keep all explicit changes whole.

    Native user intervals are lower bounds. They can expand, never shrink.
    An additional matching turn must fit whole. A host-required assistant
    source or explicit correction disqualifies this single-speaker route.
    """
    from agent_memory.retrieval.analyzer import lexical_terms, query_content_anchors
    from agent_memory.retrieval.coverage_plan import _term_key

    if type(personal) is not bool or type(required) is not tuple:
        raise ValueError("invalid host scope")
    if not personal or not _PERSONAL.search(question) or _SHARED.search(question):
        return None
    original = tuple(live.items())
    if not 1 <= len(live) <= 8 or any(
        type(s) is not Source
        or s.role not in ("user", "assistant")
        or not s.text.startswith(s.role + ": ")
        for s in live.values()
    ):
        raise ValueError("invalid speaker inventory")
    for ref in required:
        _checked(ref, live)

    def measure(parts):
        return locked_refill(question, date, parts, live, render, count, cap=cap, refill=False)

    if len({r.source for r in native}) != len(native):
        raise ValueError("duplicate native source")
    blocked = measure(native).status == "over_budget"
    if original != tuple(live.items()):
        raise ValueError("native snapshot drift")
    if not blocked:
        return None
    if any(live[r.source].role != "user" for r in required):
        return None
    if any(s.role == "assistant" and _CHANGE.search(s.text) for s in live.values()):
        return None
    anchors = {_term_key(w) for w in query_content_anchors(question)}
    if not anchors:
        return None
    floors = {r.source: r for r in native if live[r.source].role == "user"}
    if not floors:
        return None
    must = {r.source for r in required}
    options = []
    for key, src in live.items():
        if src.role != "user":
            continue
        whole = Fragment(key, src.revision, 0, len(src.text))
        floor = floors.get(key)
        if key in must or _CHANGE.search(src.text):
            options.append((whole,))
        elif floor:
            options.append((floor,) if floor == whole else (floor, whole))
        elif anchors.intersection(map(_term_key, lexical_terms(src.text[6:]))):
            options.append((None, whole))
    best, winner = None, None
    for items in product(*options):
        refs = tuple(r for r in items if r)
        plan = measure(refs)
        if plan.status != "fit":
            continue
        hits = [
            anchors.intersection(map(_term_key, lexical_terms(_checked(r, live)[1]))) for r in refs
        ]
        union = set().union(*hits)
        if not union:
            continue
        expanded = sum(
            r.source in floors and r.start == 0 and r.end == len(live[r.source].text) for r in refs
        )
        # Complementarity first, then intact primary evidence, then less input.
        key = len(union), expanded, -plan.tokens
        if best is None or key > best:
            best, winner = key, plan
    if original != tuple(live.items()) or (winner and measure(winner.refs) != winner):
        raise ValueError("proposal drift")
    return winner
