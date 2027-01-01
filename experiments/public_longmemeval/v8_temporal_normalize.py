"""P0-B bounded calendar proposals over the frozen public projection.

A normalized day is not an event date or a DateWitness. The host must
independently establish event identity, speaker, actuality, valid/known time,
and all counterevidence. Relative expressions require an explicit reviewed
reference-day binding; session metadata is never silently used as that day.
No model call, retrieval, authority, or production policy is introduced.
"""
from dataclasses import dataclass
from datetime import date, timedelta
from hashlib import sha256
import re

from .public_retrieval import BlindSession
from .v8_temporal_operand_preflight import scan_text

MONTHS = dict(zip(("jan", "feb", "mar", "apr", "may", "jun",
                   "jul", "aug", "sep", "oct", "nov", "dec"), range(1, 13)))
NAMED_MDY = re.compile(r"([a-z]+)\.?\s+(\d{1,2})(st|nd|rd|th)?,?\s+(\d{4})")
NAMED_DMY = re.compile(r"(\d{1,2})(st|nd|rd|th)?\s+([a-z]+)\.?\s+(\d{4})")
AGO = re.compile(r"(\d{1,5})\s+(days?|weeks?)\s+ago")
AHEAD = re.compile(r"in\s+(\d{1,5})\s+(days?|weeks?)")


def _day(value):
    if type(value) is not str or len(value) != 10:
        raise ValueError("exact calendar day required")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("noncanonical calendar day")
    return parsed


def source_revision(row):
    """Match the public snapshot's exact source-revision calculation."""
    if type(row) is not BlindSession or not all(
        type(x) is str and x for x in (row.source_id, row.occurred_at, row.text)
    ):
        raise ValueError("invalid blind source")
    return sha256((row.occurred_at + "\n" + row.text).encode()).hexdigest()


@dataclass(frozen=True)
class ReferenceDay:
    """Externally reviewed anchor proposal for exactly one expression.

    basis_id identifies the host's review receipt. This module checks binding,
    not receipt authenticity, timezone interpretation or semantic authority.
    """
    source_id: str
    revision: str
    span: tuple
    day: str
    basis_id: str

    def __post_init__(self):
        _day(self.day)
        if (type(self.basis_id) is not str or not self.basis_id.strip()
                or len(self.basis_id) > 128):
            raise ValueError("invalid reference day basis")


@dataclass(frozen=True)
class CalendarProposal:
    source_id: str
    revision: str
    span: tuple
    status: str
    day: str | None = None
    basis_id: str | None = None


def _named_day(text):
    m = NAMED_MDY.fullmatch(text)
    if m:
        month, day, ordinal, year = m.groups()
    else:
        m = NAMED_DMY.fullmatch(text)
        if not m:
            raise ValueError("unsupported named date")
        day, ordinal, month, year = m.groups()
    n = int(day)
    suffix = "th" if 11 <= n % 100 <= 13 else {1:"st", 2:"nd", 3:"rd"}.get(n % 10, "th")
    if ordinal is not None and ordinal != suffix:
        raise ValueError("invalid ordinal")
    return date(int(year), MONTHS[month[:3]], n)


def _relative_delta(text):
    if text in ("today", "yesterday", "tomorrow"):
        return {"today": 0, "yesterday": -1, "tomorrow": 1}[text]
    m = AGO.fullmatch(text) or AHEAD.fullmatch(text)
    if not m:
        return None
    n, unit = m.groups()
    delta = int(n) * (7 if unit.startswith("week") else 1)
    if delta > 36600:
        return None
    return -delta if text.endswith("ago") else delta


def propose_day(row, span, *, anchor=None):
    """Normalize only exact inventoried spans, never infer missing precision.

    Ambiguous numeric/partial dates, durations, calendar periods and event-
    relative before/after/later remain unresolved. No nearest-year guessing.
    """
    revision = source_revision(row)
    if (type(span) is not tuple or len(span) != 3
            or type(span[0]) is not int or type(span[1]) is not int
            or span not in (scan_text(row.text) or ())):
        raise ValueError("unbound temporal span")
    a, b, kind = span
    text = " ".join(row.text[a:b].casefold().split())

    def result(status, day=None, basis=None):
        return CalendarProposal(row.source_id, revision, span, status,
                                day.isoformat() if day is not None else None, basis)

    if anchor is not None and (type(anchor) is not ReferenceDay
                              or (anchor.source_id, anchor.revision, anchor.span)
                              != (row.source_id, revision, span)):
        raise ValueError("reference day binding mismatch")
    if kind == "invalid_iso":
        return result("invalid")
    try:
        if kind == "iso":
            return result("proposal", _day(text))
        if kind == "named_full":
            return result("proposal", _named_day(text))
        if kind in ("named_partial", "numeric"):
            return result("ambiguous")
        if kind != "relative":
            return result("unsupported")
        delta = _relative_delta(text)
        if delta is None:
            return result("unsupported")
        if anchor is None:
            return result("needs_anchor")
        return result("proposal", _day(anchor.day) + timedelta(days=delta),
                      anchor.basis_id)
    except (ValueError, KeyError, OverflowError):
        return result("invalid")


def verify_proposal(row, proposal, *, anchor=None):
    """Recompute a proposal against the original source; not an entailment gate."""
    if type(proposal) is not CalendarProposal or proposal.status != "proposal":
        return False
    try:
        return proposal == propose_day(row, proposal.span, anchor=anchor)
    except (ValueError, TypeError):
        return False
