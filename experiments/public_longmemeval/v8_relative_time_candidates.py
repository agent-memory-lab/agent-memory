"""R6c: blind calendar candidates, never verified event witnesses.

The source-local calendar day is a hypothetical reference, not an event date.
No semantic inference, authorization grant, model call, or raw-text logging.
"""
import argparse
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re

from . import v8_active_qa as qa
from . import v8_shared_shard as shards

POLICY = "relative-calendar-candidate/1"
NUMBERS = {w: i for i, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve".split(), 1)}
NUMBER = r"(?:\d{1,4}|" + "|".join(NUMBERS) + r")"
OFFSET = rf"({NUMBER}) (days?|weeks?|months?|years?) ago"
SURFACE = re.compile(
    rf"\b(?:day (?:before yesterday|after tomorrow)|yesterday|today|tomorrow|"
    rf"{OFFSET}|(?:last|next|this) (?:week|month|year))\b", re.I
)


@dataclass(frozen=True, slots=True)
class CalendarCandidate:
    source_key: str
    source_sha256: str
    occurred_at: str
    start: int
    end: int
    expression: str
    lower: str | None
    upper: str | None
    precision: str
    policy: str = POLICY
    semantic_status: str = "unverified"


def _month(d, delta):
    y, m = divmod(d.year * 12 + d.month - 1 + delta, 12)
    return date(y, m + 1, 1)


def normalize(expression, reference_day):
    """Inclusive bounds, assuming source-local day and Monday-based weeks.

    Month/year offsets remain unknown; no guessed day-of-month.
    """
    if type(reference_day) is not date or type(expression) is not str:
        raise ValueError("typed_reference_required")
    s = expression.casefold()
    offsets = {"day before yesterday": -2, "yesterday": -1,
               "today": 0, "tomorrow": 1, "day after tomorrow": 2}
    try:
        if s in offsets:
            a = reference_day + timedelta(days=offsets[s])
            return a, a, "day"
        m = re.fullmatch(OFFSET, s)
        if m and m[2] in ("day", "days", "week", "weeks"):
            n = int(m[1]) if m[1].isdigit() else NUMBERS[m[1]]
            a = reference_day - timedelta(days=n * (7 if m[2].startswith("week") else 1))
            return a, a, "day"
        m = re.fullmatch(r"(last|next|this) (week|month|year)", s)
        if m:
            shift = {"last": -1, "this": 0, "next": 1}[m[1]]
            if m[2] == "week":
                a = reference_day - timedelta(days=reference_day.weekday()) + timedelta(weeks=shift)
                b = a + timedelta(days=6)
            elif m[2] == "month":
                a = _month(reference_day, shift)
                b = _month(reference_day, shift + 1) - timedelta(days=1)
            else:
                a = date(reference_day.year + shift, 1, 1)
                b = date(reference_day.year + shift, 12, 31)
            return a, b, "interval"
    except (OverflowError, ValueError):
        pass
    return None, None, "unknown"


def candidates(source_key, occurred_at, text):
    if any(type(x) is not str or not x for x in (source_key, occurred_at, text)):
        raise ValueError("source_fields_required")
    stamp = datetime.fromisoformat(occurred_at)
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("explicit_source_offset_required")
    checksum = sha256((occurred_at + "\n" + text).encode()).hexdigest()
    result = []
    for m in SURFACE.finditer(text):
        lo, hi, precision = normalize(m.group(), stamp.date())
        result.append(CalendarCandidate(source_key, checksum, occurred_at, m.start(), m.end(),
                                        m.group(), lo.isoformat() if lo else None,
                                        hi.isoformat() if hi else None, precision))
    return tuple(result)


def verify(candidate, source_key, occurred_at, text):
    """Recompute all fields; binding is not semantic verification."""
    return type(candidate) is CalendarCandidate and candidate in candidates(source_key, occurred_at, text)


def summarize(rows):
    by_precision = dict.fromkeys(("day", "interval", "unknown"), 0)
    source_counts = dict.fromkeys(by_precision, 0)
    for row in rows:
        counts = dict.fromkeys(by_precision, 0)
        for c in candidates(row.source_id, row.occurred_at, row.text):
            counts[c.precision] += 1
        for key in counts:
            by_precision[key] += counts[key]
            source_counts[key] += bool(counts[key])
    return {"records": len(rows), "expressions": by_precision, "sources": source_counts}


def collect(queries, corpus, cohort):
    if len(cohort) != 50 or set(queries) != set(corpus) or set(queries) != set(cohort):
        raise ValueError("fixed_development_cohort_required")
    rows = []
    for key in sorted(cohort):
        q, c = queries[key], corpus[key]
        if set(q) != {"case_id", "question", "question_date"} or q["case_id"] != key or c["case_id"] != key:
            raise ValueError("blind_identity_mismatch")
        pool = qa.projection(c, q["question_date"])
        ordered = [pool[k] for k in sorted(pool)]
        ranked = qa.bm25(q["question"], ordered, 64)
        if len(set(ranked)) != len(ranked) or not set(ranked) <= set(pool):
            raise ValueError("invalid_candidate_pool")
        rows.append({"case_id": key, "visible": summarize(ordered),
                     "top64": summarize([pool[k] for k in ranked])})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prepared", type=Path)
    args = parser.parse_args()
    cohort = shards.official_cohort()
    queries, corpus = qa.dev_inputs(args.prepared)
    rows = collect(queries, corpus, cohort)
    payload = json.dumps(rows, sort_keys=True, separators=(",", ":"))
    totals = {}
    for scope in ("visible", "top64"):
        totals[scope] = {
            "records": sum(r[scope]["records"] for r in rows),
            "cases_by_precision": {k: sum(bool(r[scope]["expressions"][k]) for r in rows)
                                   for k in ("day", "interval", "unknown")},
            "expressions": {k: sum(r[scope]["expressions"][k] for r in rows)
                            for k in ("day", "interval", "unknown")},
        }
    for row in rows:
        print("RELATIVE_TIME_ROW", json.dumps(row, sort_keys=True))
    print("RELATIVE_TIME_RESULT", json.dumps({
        "policy": POLICY, "cases": len(rows), "cohort_sha": shards.cohort_digest(cohort),
        "rows_sha256": sha256(payload.encode()).hexdigest(), "totals": totals,
        "verified_events": 0, "generation_calls": 0, "qa_accuracy": None, "formal_gate": False,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
