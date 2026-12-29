"""R12-R6a: blind temporal-expression inventory, not semantic date witnesses.

Count literal surfaces separately from conversation timestamps over the visible
development corpus and its unchanged BM25 Top-64. No labels, generation,
normalization to an event day, answer scoring or changes to retrieval policy.
"""
import argparse
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re

from . import v8_active_qa as qa
from . import v8_shared_shard as shards

ISO = re.compile(r"(?<![\w-])\d{4}-\d{2}-\d{2}(?![\w-])")
# English lexical surfaces only; not an exhaustive time-expression parser.
MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
DAY = r"(?:[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?"
NUMBER = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|a|an|couple(?: of)?)"
UNIT = r"(?:hours?|days?|weeks?|months?|years?)"
PATTERNS = {
    "month_day": re.compile(rf"\b(?:{MONTH}\.?\s+{DAY}|{DAY}\s+(?:of\s+)?{MONTH}\.?)\b", re.I),
    "numeric_date": re.compile(r"(?<![\w/])\d{1,2}/\d{1,2}(?:/\d{2,4})?(?![\w/])"),
    "relative": re.compile(rf"\b(?:yesterday|tomorrow|today|(?:last|next|this|previous)\s+(?:day|week|month|year|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)|{NUMBER}\s+{UNIT}\s+(?:ago|before|after|later)|in\s+{NUMBER}\s+{UNIT})\b", re.I),
    "duration": re.compile(rf"\b{NUMBER}\s+{UNIT}\b", re.I),
    "weekday": re.compile(r"\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b", re.I),
}
KINDS = ("iso_day", "invalid_iso", *PATTERNS)
CUES = re.compile(r"\b(?:when|how long|how many (?:days|weeks|months|years)|before|after|earlier|later|first|last|most recent|as of)\b", re.I)


def surfaces(text):
    """Return counts, never infer what event or entity a date describes."""
    out = dict.fromkeys(KINDS, 0)
    for match in ISO.finditer(text):
        try:
            date.fromisoformat(match.group())
        except ValueError:
            out["invalid_iso"] += 1
        else:
            out["iso_day"] += 1
    for name, pattern in PATTERNS.items():
        out[name] = sum(1 for _ in pattern.finditer(text))
    return out


def summarize(rows):
    counts = dict.fromkeys(KINDS, 0)
    sources = dict.fromkeys(KINDS, 0)
    with_surface = 0
    for row in rows:
        # Only body text: occurred_at is a separate observation coordinate.
        found = surfaces(row.text)
        with_surface += any(found[k] for k in KINDS if k != "invalid_iso")
        for key in KINDS:
            counts[key] += found[key]
            sources[key] += bool(found[key])
    return dict(records=len(rows), with_surface=with_surface, occurrences=counts,
                sources=sources)


def inventory(query, pool):
    if set(query) != {"case_id", "question", "question_date"}:
        raise ValueError("unexpected query metadata")
    ordered = [pool[k] for k in sorted(pool)]
    ranked = qa.bm25(query["question"], ordered, 64)
    if len(set(ranked)) != len(ranked) or not set(ranked) <= set(pool):
        raise ValueError("invalid candidate pool")
    return dict(case_id=query["case_id"], lexical_question_cue=bool(CUES.search(query["question"])),
                question_surfaces=surfaces(query["question"]),
                visible=summarize(ordered), top64=summarize([pool[k] for k in ranked]))


def collect(queries, corpus, cohort):
    if len(cohort) != 50 or set(queries) != set(corpus) or set(queries) != set(cohort):
        raise ValueError("fixed development cohort required")
    rows = []
    for key in sorted(cohort):
        q, c = queries[key], corpus[key]
        if q["case_id"] != key or c["case_id"] != key:
            raise ValueError("case identity drift")
        rows.append(inventory(q, qa.projection(c, q["question_date"])))
    return rows


def aggregate(rows):
    result = {}
    for scope in ("visible", "top64"):
        result[scope] = dict(
            records=sum(r[scope]["records"] for r in rows),
            with_surface=sum(r[scope]["with_surface"] for r in rows),
            cases_with_surface=sum(bool(r[scope]["with_surface"]) for r in rows),
            cases_by_kind={k: sum(bool(r[scope]["sources"][k]) for r in rows) for k in KINDS},
            sources_by_kind={k: sum(r[scope]["sources"][k] for r in rows) for k in KINDS},
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prepared", type=Path)
    args = parser.parse_args()
    cohort = shards.official_cohort()
    queries, corpus = qa.dev_inputs(args.prepared)
    rows = collect(queries, corpus, cohort)
    payload = json.dumps(rows, sort_keys=True, separators=(",", ":"))
    for row in rows:
        print("TEMPORAL_INVENTORY_ROW", json.dumps(row, sort_keys=True, separators=(",", ":")))
    print("TEMPORAL_INVENTORY_RESULT", json.dumps(dict(
        schema="v8-temporal-inventory/1", cohort_sha=shards.cohort_digest(cohort),
        rows_sha256=sha256(payload.encode()).hexdigest(), cases=len(rows),
        lexical_question_cues=sum(r["lexical_question_cue"] for r in rows),
        all=aggregate(rows), cue_subset=aggregate([r for r in rows if r["lexical_question_cue"]]),
        generation_calls=0, formal_gate=False, qa_accuracy=None), sort_keys=True))


if __name__ == "__main__":
    main()
