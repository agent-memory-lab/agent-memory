"""R12-G private paired Reader diagnostic, never a production delivery path.

Callers must isolate any evaluator-selected source coordinates in a development-only
workspace. This module accepts no labels or answers in the rendered Reader input.
The guided arm changes only the instruction, not retrieval or output grammar.
"""
from datetime import datetime
from hashlib import sha256

from . import v8_active_qa as qa

GUIDED = qa.ANSWER + (
    " Before answering, check that each requested part belongs to the right "
    "speaker and time. Resolve corrections and compute any required comparison. "
    "Return only the same final answer format, not your notes."
)
SYSTEMS = (("direct", qa.ANSWER), ("guided", GUIDED))


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def prepare_packet(query, pool, keys, count, limit=qa.INPUT):
    """Admit an exact packet or report why it cannot be compared.

    Never silently trim a required occurrence, substitute another source, or
    represent an empty oracle packet as evidence of an unanswerable question.
    """
    if set(query) != {"case_id", "question", "question_date"}:
        raise ValueError("unexpected query metadata")
    if type(limit) is not int or not 0 < limit <= qa.INPUT:
        raise ValueError("invalid input allowance")
    keys = tuple(keys)
    if not keys or len(set(keys)) != len(keys):
        raise ValueError("empty or duplicate requested occurrence")
    cutoff = datetime.fromisoformat(query["question_date"])
    if cutoff.tzinfo is None:
        raise ValueError("naive question time")
    rows = []
    for key in keys:
        row = pool.get(key)
        if row is None:
            return {"status": "not_visible"}
        when = datetime.fromisoformat(row.occurred_at)
        if when.tzinfo is None or row.source_id != key:
            raise ValueError("invalid occurrence identity or time")
        if when > cutoff:
            return {"status": "not_visible"}
        rows.append(row)
    if len(rows) > 24:
        return {"status": "over_budget"}
    requests = {}
    for name, system in SYSTEMS:
        prompt = qa.prompt(system, query, rows)
        tokens = count(prompt)
        if type(tokens) is not int or tokens <= 0:
            raise ValueError("invalid tokenizer count")
        requests[name] = (prompt, tokens)
    if any(n > limit for _, n in requests.values()):
        return {"status": "over_budget"}
    return {"status": "ready", "keys": keys, "requests": requests}


def proposal(raw, keys):
    raw = raw.strip()
    if qa.CONTROL.search(raw) or "\n" in raw or "\r" in raw:
        return {"status": "invalid", "private_answer": "", "cited": []}
    if raw.casefold() == "abstain":
        return {"status": "abstain", "private_answer": "", "cited": []}
    label, sep, answer = raw.partition(":")
    try:
        cited = qa.refs(label.strip(), keys)
        if not sep or not answer.strip() or answer.strip().casefold() == "abstain":
            raise ValueError("invalid answer")
    except ValueError:
        return {"status": "invalid", "private_answer": "", "cited": []}
    return {"status": "hypothesis", "private_answer": answer.strip(), "cited": list(cited)}


def run_pair(query, pool, keys, count, predict, *, limit=qa.INPUT, reverse=False):
    """At most two single-call arms; identical ordered evidence and output cap.

    Input SHA binds the actual rendered request. Response SHA binds the returned
    adapter string (including INVALID on truncation), not hidden model tokens.
    Returned proposals are private hypotheses; no authority or entailment proof.
    A failure stops immediately; never retry implicitly.
    """
    packet = prepare_packet(query, pool, keys, count, limit)
    if packet["status"] != "ready":
        return dict(packet, arms={}, delivery_status="partial")
    arms = {}
    order = tuple(reversed(SYSTEMS)) if reverse else SYSTEMS
    for name, _ in order:
        prompt, expected = packet["requests"][name]
        raw, inp, out = predict(prompt)
        if (type(raw) is not str or type(inp) is not int or inp != expected
                or type(out) is not int or not 0 <= out <= qa.OUTPUT):
            raise ValueError("invalid physical Reader receipt")
        arms[name] = dict(proposal(raw, packet["keys"]), calls=1, input=inp, output=out,
                          prompt_sha256=digest(prompt), response_sha256=digest(raw))
    return {"status": "ready", "arms": arms, "delivery_status": "partial"}
