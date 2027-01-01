"""P0-B blind temporal expression inventory, not semantic witness creation.

Reconstruct the sealed 1024-token P0-A BM25 packet before measuring its
literal temporal expressions. Compare with the same ranked candidate pool.
No model generation, label input, date inference or delivery authority.
Offsets refer to the exact role-prefixed public projection, not raw storage.
"""
import argparse
from collections import Counter
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re

from . import v8_relation_preflight as prior

SEAL = "986299c1a3985c1309b50260e34c0540f094309b41bfbf148f591c8cb4ad77a4"
MAX_CHARS = 16384
MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
DAY = r"(?:[0-9]{1,2})(?:st|nd|rd|th)?"
UNIT = r"(?:days?|weeks?|months?|years?)"
PATTERN = re.compile(
    r"(?P<iso>(?<![\w-])[0-9]{4}-[0-9]{2}-[0-9]{2}(?![\w-]))"
    + rf"|(?P<named_full>\b(?:{MONTH}\.?\s+{DAY},?\s+[0-9]{{4}}|{DAY}\s+{MONTH}\.?\s+[0-9]{{4}})\b)"
    + rf"|(?P<named_partial>\b(?:{MONTH}\.?\s+{DAY}|{DAY}\s+{MONTH})\b)"
    + r"|(?P<numeric>(?<![\w/])[0-9]{1,4}/[0-9]{1,2}(?:/[0-9]{2,4})?(?![\w/]))"
    + rf"|(?P<relative>\b(?:today|yesterday|tomorrow|(?:last|next|this)\s+(?:day|week|month|year|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)|[0-9]+\s+{UNIT}\s+(?:ago|later|before|after)|in\s+[0-9]+\s+{UNIT})\b)"
    + rf"|(?P<duration>\b[0-9]+\s+{UNIT}\b)", re.I,
)
KINDS = ("iso", "invalid_iso", "named_full", "named_partial", "numeric", "relative", "duration")


def scan_text(text):
    """Preserve each exact coordinate; never infer event identity or normalize.

    A valid ISO literal is a syntactic candidate for DateWitness, not a witness.
    Other patterns are lexical diagnostics and can match non-event expressions.
    Fail explicitly on long records rather than silently truncate.
    """
    if type(text) is not str:
        raise ValueError("invalid projection text")
    if len(text) > MAX_CHARS:
        return None
    spans = []
    for m in PATTERN.finditer(text):
        kind = m.lastgroup
        if kind == "iso":
            try:
                date.fromisoformat(m.group())
            except ValueError:
                kind = "invalid_iso"
        spans.append((m.start(), m.end(), kind))
    return tuple(spans)


def inventory(pool, keys):
    if (len(keys) > 64 or len(set(keys)) != len(keys)
            or not set(keys) <= set(pool)):
        raise ValueError("invalid frozen candidate keys")
    counts, dates, sources = Counter(), set(), []
    skipped = 0
    for key in keys:
        text = pool[key].text
        spans = scan_text(text)  # occurred_at is deliberately NOT scanned
        if spans is None:
            skipped += 1
            continue
        if spans:
            sources.append(dict(key=key, text_sha256=sha256(text.encode()).hexdigest(),
                                spans=spans))
        for start, stop, kind in spans:
            counts[kind] += 1
            if kind == "iso":
                dates.add(text[start:stop])
    return dict(counts={k: counts[k] for k in KINDS},
                distinct_iso_days=len(dates), skipped_long_records=skipped,
                sources=sources)


def aggregate(rows):
    result = {}
    for view in ("ranked", "packed"):
        items = [r[view] for r in rows]
        result[view] = dict(
            mentions={k: sum(x["counts"][k] for x in items) for k in KINDS},
            cases_with={k: sum(x["counts"][k] > 0 for x in items) for k in KINDS},
            cases_two_distinct_iso=sum(x["distinct_iso_days"] >= 2 for x in items),
            cases_with_skipped_records=sum(x["skipped_long_records"] > 0 for x in items),
            skipped_long_records=sum(x["skipped_long_records"] for x in items),
        )
    result["two_iso_lost_in_packet"] = sum(
        r["ranked"]["distinct_iso_days"] >= 2 > r["packed"]["distinct_iso_days"]
        for r in rows)
    return result


def audit(prepared, count):
    frozen = prior.preflight(prepared, count, limit=1024, core_limit=768)
    if sha256(json.dumps(frozen, sort_keys=True).encode()).hexdigest() != SEAL:
        raise ValueError("prior blind packet seal mismatch")
    queries, corpus = prior.qa.dev_inputs(prepared)
    rows = []
    for plan in frozen["rows"]:
        key = plan["case_id"]
        query = queries[key]
        pool = prior.qa.projection(corpus[key], query["question_date"])
        packet = plan["arms"]["full"]
        if packet["status"] != "ready" or not set(packet["packet"]) <= set(plan["ranked"]):
            raise ValueError("unexpected frozen packet status")
        rendered = prior.qa.prompt(prior.qa.ANSWER, query, [pool[k] for k in packet["packet"]])
        if (count(rendered) != packet["prompt_tokens"]
                or sha256(rendered.encode()).hexdigest() != packet["prompt_sha256"]):
            raise ValueError("frozen prompt mismatch")
        rows.append(dict(case_id=key, prompt_sha256=packet["prompt_sha256"],
                         ranked=inventory(pool, plan["ranked"]),
                         packed=inventory(pool, packet["packet"])))
    if len(rows) != 50 or {r["case_id"] for r in rows} != set(queries):
        raise ValueError("development cohort drift")
    return dict(schema="v8-temporal-operand-preflight/1", packet_seal=SEAL,
                cases=len(rows), summary=aggregate(rows), rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepared", required=True, type=Path)
    parser.add_argument("--weights", required=True, type=Path)
    args = parser.parse_args()
    count, _, physical = prior.qa.load_model(args.weights / prior.qa.MODEL, max_calls=100)
    report = audit(args.prepared, count)
    if any(physical.values()):
        raise ValueError("unexpected model generation")
    print("TEMPORAL_OPERAND_PREFLIGHT", json.dumps(dict(
        schema=report["schema"], cases=report["cases"], packet_seal=SEAL,
        inventory_seal=sha256(json.dumps(report, sort_keys=True).encode()).hexdigest(),
        reader_calls=0, **report["summary"]), sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
