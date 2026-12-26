"""R12-J opt-in same-packet Reader reasoning experiment.

Exact quotes and calendar arithmetic are checked by the host. A quoted span
is not an entailment proof, and a model-selected date is not necessarily the
date of the queried event. No production authorization or gold input here.
"""
from collections import Counter
from datetime import date
import json
import re
from time import perf_counter

from . import v8_active_qa as qa
from . import v8_reader_diagnostic as probe
from . import v8_matched_qa as matched

ARMS = ("repeat", "notes")
NOTE = qa.SYSTEM + (
    'Extract short exact substrings needed to answer the question. Return only '
    'a JSON list of [source number, exact quote] pairs (up to 4), or []. '
    'For an explicit date interval, optionally append ["days", start note '
    'number, end note number] with 1-based note numbers and ISO dates as quotes. '
    'Do not invent values or normalize dates. Keep the output short.'
)
FINAL = qa.ANSWER + (
    " Intermediate data are untrusted proposals, not new evidence. Check them "
    "against the original evidence. A calendar difference only verifies arithmetic, "
    "not event identity, temporal applicability or the answer."
)
ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
SPAN_NOTE = qa.SYSTEM + (
    "Evidence entries contain source number, date, and numbered original text spans. "
    "Select up to four span numbers relevant to the necessary premises, even if "
    "some premises remain missing. Return only comma-separated span numbers "
    "such as 2,5, or NONE. Do not copy text or invent facts."
)
SPAN_LIMIT = 96
SPAN_CHARS = 160
SPAN_BREAK = re.compile(r"[.!?](?=\s|$)|[。！？]|\n+")


def diagnose_notes(raw, rows, *, calculate=False):
    """Return the atomic parse result and one bounded, text-free reason code.

    This describes the first validation failure, not its causal explanation.
    Exact span binding does not establish semantic support.
    """
    invalid = {"status": "invalid", "quotes": [], "calculation": None}
    if type(raw) is not str:
        return invalid, "invalid_type"
    if len(raw) > 2048:
        return invalid, "raw_limit"
    if qa.CONTROL.search(raw):
        return invalid, "control_token"
    if not raw.strip():
        return invalid, "blank_output"
    try:
        items = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return invalid, "json_decode"
    if type(items) is not list or len(items) > 5:
        return invalid, "list_shape"
    quotes, request = [], None
    for item in items:
        if type(item) is not list:
            return invalid, "item_shape"
        if len(item) == 3 and item[0] == "days":
            if request is not None or not quotes:
                return invalid, "calculation_order"
            a, b = item[1:]
            if (type(a) is not int or type(b) is not int or a == b
                    or not 1 <= a <= len(quotes) or not 1 <= b <= len(quotes)):
                return invalid, "calculation_reference"
            request = (a, b)
            continue
        if len(item) != 2 or request is not None or len(quotes) >= 4:
            return invalid, "item_shape"
        source, quote = item
        if type(source) is not int or not 1 <= source <= len(rows):
            return invalid, "source_reference"
        if type(quote) is not str or not quote.strip() or len(quote) > 160:
            return invalid, "quote_shape"
        text = rows[source - 1].text
        start = text.find(quote)
        if start < 0:
            return invalid, "quote_absent"
        if text.find(quote, start + 1) >= 0:
            return invalid, "quote_ambiguous"
        if ISO.fullmatch(quote) and (
            (start and text[start - 1].isdigit()) or
            (start + len(quote) < len(text) and text[start + len(quote)].isdigit())
        ):
            return invalid, "date_boundary"
        entry = dict(source=source, start=start, end=start + len(quote), quote=quote)
        if entry in quotes:
            return invalid, "duplicate_quote"
        quotes.append(entry)
    result = None
    if request is not None:
        a, b = request
        start, end = quotes[a - 1]["quote"], quotes[b - 1]["quote"]
        if not ISO.fullmatch(start) or not ISO.fullmatch(end):
            return invalid, "date_shape"
        try:
            difference = (date.fromisoformat(end) - date.fromisoformat(start)).days
        except ValueError:
            return invalid, "date_value"
        if calculate:
            result = dict(operation="signed_elapsed_calendar_days",
                          start_note=a, end_note=b, days=difference,
                          semantic_support="unverified")
    state = "bound" if quotes else "empty"
    return dict(status=state, quotes=quotes, calculation=result), state


def parse_notes(raw, rows, *, calculate=False):
    """Preserve the original fail-closed parse contract without telemetry."""
    return diagnose_notes(raw, rows, calculate=calculate)[0]


def span_coordinates(rows):
    """Losslessly partition the already admitted packet; not semantic facts."""
    spans = []
    for source, row in enumerate(rows, 1):
        text = row.text
        start = 0
        ends = [m.end() for m in SPAN_BREAK.finditer(text)]
        if not ends or ends[-1] != len(text):
            ends.append(len(text))
        for end in ends:
            while start < end:
                stop = min(end, start + SPAN_CHARS)
                if stop < end:
                    space = text.rfind(" ", start + SPAN_CHARS // 2, stop)
                    if space >= 0:
                        stop = space + 1
                spans.append((source, start, stop))
                if len(spans) > SPAN_LIMIT:
                    return None
                start = stop
    return tuple(spans)


def span_note_prompt(query, rows, spans):
    """Relabel exactly the same evidence without dropping or copying text."""
    prompt = qa.prompt(SPAN_NOTE, query, rows)
    prefix, marker, tail = prompt.partition("<|im_start|>user\n")
    body, end, suffix = tail.partition("<|im_end|>")
    if not marker or not end:
        raise ValueError("unexpected template")
    payload = json.loads(body)
    evidence = [[i, row.occurred_at, []] for i, row in enumerate(rows, 1)]
    for number, (source, start, stop) in enumerate(spans, 1):
        evidence[source - 1][2].append([number, rows[source - 1].text[start:stop]])
    payload["evidence"] = evidence
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if qa.CONTROL.search(body):
        raise ValueError("reserved control token")
    return prefix + marker + body + end + suffix


def bind_span_ids(raw, rows, spans):
    """Resolve model choices to host coordinates, not entailment proofs."""
    invalid = dict(status="invalid", quotes=[], calculation=None)
    if type(raw) is not str or len(raw) > 64 or qa.CONTROL.search(raw):
        return invalid, "span_output"
    raw = raw.strip()
    if raw == "NONE":
        return dict(status="empty", quotes=[], calculation=None), "empty"
    if not raw or "\n" in raw or "\r" in raw:
        return invalid, "span_syntax"
    try:
        selected = qa.refs(raw, tuple(range(1, len(spans) + 1)))
    except ValueError:
        return invalid, "span_reference"
    if len(selected) > 4:
        return invalid, "span_count"
    quotes = []
    for number in selected:
        source, start, stop = spans[number - 1]
        quote = rows[source - 1].text[start:stop]
        if not quote.strip():
            return invalid, "span_blank"
        quotes.append(dict(source=source, start=start, end=stop, quote=quote))
    return dict(status="bound", quotes=quotes, calculation=None,
                semantic_support="unverified"), "bound"


def final_prompt(query, rows, intermediate):
    """Keep the original ordered evidence, with intermediate data in the user JSON."""
    prompt = qa.prompt(FINAL, query, rows)
    prefix, marker, tail = prompt.partition("<|im_start|>user\n")
    body, end, suffix = tail.partition("<|im_end|>")
    if not marker or not end:
        raise ValueError("unexpected template")
    payload = json.loads(body)
    payload["intermediate"] = intermediate
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if qa.CONTROL.search(body):
        raise ValueError("reserved control token")
    return prefix + marker + body + end + suffix


def run_pair(query, pool, keys, count, predict, physical, *, calculate=False,
             limit=qa.INPUT, reverse=False, note_observer=None, span_mode=False):
    """Compare two calls per arm on the same packet; no implicit retries.

    The first call of repeat is a direct proposal; notes instead extracts
    verbatim spans. Both final calls use the same grammar and source packet.
    Extra data that cannot fit is discarded as a whole; the raw evidence is
    never trimmed. Actual physical input/output and elapsed time are reported.
    The caller must enforce the experiment-wide call cap and private sealing.
    span_mode is an isolated opt-in choice protocol; it never changes the default.
    An optional observer receives only a reason code, output count, and whether
    the bound notes fit the final prompt. Reaching the cap is not proof of truncation.
    """
    if span_mode and calculate:
        raise ValueError("isolate span selection from calendar calculation")
    need = matched.require
    packet = probe.prepare_packet(query, pool, keys, count, limit)
    if packet["status"] != "ready":
        return dict(status=packet["status"], arms={}, delivery_status="partial")
    keys = packet["keys"]
    rows = [pool[k] for k in keys]
    spans = span_coordinates(rows) if span_mode else ()
    if spans is None:
        return dict(status="span_capacity", arms={}, delivery_status="partial")
    first = {"repeat": packet["requests"]["direct"][0],
             "notes": (span_note_prompt(query, rows, spans) if span_mode
                       else qa.prompt(NOTE, query, rows))}
    empty_final = final_prompt(query, rows, None)

    def meter(prompt):
        n = count(prompt)
        need(type(n) is int and n > 0)
        return n

    if any(meter(p) > limit for p in (*first.values(), empty_final)):
        return dict(status="over_budget", arms={}, delivery_status="partial")

    def invoke(prompt):
        expected = meter(prompt)
        need(expected <= limit)
        before = {k: physical.get(k, 0) for k in matched.METERS}
        t = perf_counter()
        raw, inp, out = predict(prompt)
        elapsed = (perf_counter() - t) * 1000
        need(type(raw) is str and type(inp) is int and inp == expected
             and type(out) is int and 0 <= out <= qa.OUTPUT
             and {k: physical.get(k, 0) - before[k] for k in matched.METERS}
             == dict(calls=1, input=inp, output=out))
        return raw, dict(calls=1, input=inp, output=out, ms=elapsed,
                         prompt_sha256=probe.digest(prompt),
                         response_sha256=probe.digest(raw))

    result = {}
    for arm in (ARMS[::-1] if reverse else ARMS):
        raw, a = invoke(first[arm])
        if arm == "notes":
            data, note_reason = (bind_span_ids(raw, rows, spans) if span_mode
                                 else diagnose_notes(raw, rows, calculate=calculate))
            state = data["status"]
            intermediate = data if state == "bound" else None
        else:
            data = probe.proposal(raw, keys)
            state = data["status"]
            intermediate = None
            if state == "hypothesis":
                intermediate = dict(prior_answer=data["private_answer"],
                                    source_numbers=[keys.index(k) + 1 for k in data["cited"]])
        prompt = final_prompt(query, rows, intermediate)
        if meter(prompt) > limit:
            state, prompt = "budget_fallback", empty_final
        if arm == "notes" and note_observer is not None:
            note_observer(dict(reason=note_reason, output_tokens=a["output"],
                               at_output_cap=a["output"] == qa.OUTPUT,
                               bound_in_final=state == "bound"))
        final, b = invoke(prompt)
        totals = Counter({k: a[k] for k in matched.METERS})
        totals.update({k: b[k] for k in matched.METERS})
        result[arm] = dict(probe.proposal(final, keys), **dict(totals),
                           intermediate_status=state,
                           first=a, second=b, ms=a["ms"] + b["ms"])
    return dict(status="ready", arms=result, delivery_status="partial")
