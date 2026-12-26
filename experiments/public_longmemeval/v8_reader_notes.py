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


def parse_notes(raw, rows, *, calculate=False):
    """Atomic validation: any malformed or ambiguous span discards the proposal.

    Date subtraction is signed elapsed calendar days, not inclusive counts.
    Only exact ISO date strings are executable; no inferred relative dates.
    """
    invalid = {"status": "invalid", "quotes": [], "calculation": None}
    if type(raw) is not str or len(raw) > 2048 or qa.CONTROL.search(raw):
        return invalid
    try:
        items = json.loads(raw)
        if type(items) is not list or len(items) > 5:
            raise ValueError
        quotes, request = [], None
        for item in items:
            if type(item) is not list:
                raise ValueError
            if len(item) == 3 and item[0] == "days":
                if request is not None or not quotes:
                    raise ValueError
                a, b = item[1:]
                if (type(a) is not int or type(b) is not int or a == b
                        or not 1 <= a <= len(quotes) or not 1 <= b <= len(quotes)):
                    raise ValueError
                request = (a, b)
                continue
            if len(item) != 2 or request is not None or len(quotes) >= 4:
                raise ValueError
            source, quote = item
            if (type(source) is not int or not 1 <= source <= len(rows)
                    or type(quote) is not str or not quote.strip() or len(quote) > 160):
                raise ValueError
            text = rows[source - 1].text
            start = text.find(quote)
            if start < 0 or text.find(quote, start + 1) >= 0:
                raise ValueError
            # A matching prefix of a longer digit string is not a date literal.
            if ISO.fullmatch(quote) and (
                (start and text[start - 1].isdigit()) or
                (start + len(quote) < len(text) and text[start + len(quote)].isdigit())
            ):
                raise ValueError
            entry = dict(source=source, start=start, end=start + len(quote), quote=quote)
            if entry in quotes:
                raise ValueError
            quotes.append(entry)
        result = None
        if request is not None:
            a, b = request
            start, end = quotes[a - 1]["quote"], quotes[b - 1]["quote"]
            if not ISO.fullmatch(start) or not ISO.fullmatch(end):
                raise ValueError
            difference = (date.fromisoformat(end) - date.fromisoformat(start)).days
            if calculate:
                result = dict(operation="signed_elapsed_calendar_days",
                              start_note=a, end_note=b, days=difference,
                              semantic_support="unverified")
        return dict(status="bound" if quotes else "empty", quotes=quotes, calculation=result)
    except (ValueError, TypeError, RecursionError):
        return invalid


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
             limit=qa.INPUT, reverse=False):
    """Compare two calls per arm on the same packet; no implicit retries.

    The first call of repeat is a direct proposal; notes instead extracts
    verbatim spans. Both final calls use the same grammar and source packet.
    Extra data that cannot fit is discarded as a whole; the raw evidence is
    never trimmed. Actual physical input/output and elapsed time are reported.
    The caller must enforce the experiment-wide call cap and private sealing.
    """
    need = matched.require
    packet = probe.prepare_packet(query, pool, keys, count, limit)
    if packet["status"] != "ready":
        return dict(status=packet["status"], arms={}, delivery_status="partial")
    keys = packet["keys"]
    rows = [pool[k] for k in keys]
    first = {"repeat": packet["requests"]["direct"][0],
             "notes": qa.prompt(NOTE, query, rows)}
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
            data = parse_notes(raw, rows, calculate=calculate)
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
        final, b = invoke(prompt)
        totals = Counter({k: a[k] for k in matched.METERS})
        totals.update({k: b[k] for k in matched.METERS})
        result[arm] = dict(probe.proposal(final, keys), **dict(totals),
                           intermediate_status=state,
                           first=a, second=b, ms=a["ms"] + b["ms"])
    return dict(status="ready", arms=result, delivery_status="partial")
