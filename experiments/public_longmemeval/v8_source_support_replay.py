"""R12-P3: replay exact blind Reader input for two independent support views.

Private experimental data only. No labels, benchmark scores, or delivery
authority. The trusted caller freezes the digest before invoking this review.
The old 768-token judge may reject long inputs; never trim or retry them.
"""
from datetime import datetime

from . import v8_active_qa as qa
from . import v8_reader_diagnostic as reader
from . import v8_source_support_probe as support


def fingerprint(obj):
    return reader.digest(support.canonical(obj))


def freeze(query, record, keys, prompt, raw):
    """Bind the exact sent prompt and adapter response, not hidden model tokens."""
    if set(query) != {"case_id", "question", "question_date"} or query["case_id"] != record.get("case_id"):
        raise ValueError("invalid blind query")
    if type(raw) is not str or type(prompt) is not str:
        raise ValueError("invalid Reader response or prompt")
    pool = qa.projection(record, query["question_date"])
    keys = tuple(keys)
    if not 1 <= len(keys) <= 24 or len(set(keys)) != len(keys) or not set(keys) <= set(pool):
        raise ValueError("invalid or invisible source packet")
    rows = [pool[k] for k in keys]
    if qa.prompt(qa.ANSWER, query, rows) != prompt:
        raise ValueError("Reader prompt mismatch")
    sources = [{"id": k, "ordinal": i, "date": row.occurred_at, "text": row.text}
               for i, (k, row) in enumerate(zip(keys, rows, strict=True), 1)]
    return dict(schema="v8-source-support-replay/1", query=dict(query),
                sources=sources, prompt_sha256=reader.digest(prompt),
                raw=raw, response_sha256=reader.digest(raw))


def review(query, record, sealed, expected_sha, classify):
    """Verify all bytes and provenance before asking either question.

    The two views differ only in which of the actually sent sources are shown.
    Keep original order, as-of date, speaker and original source ordinal.
    A cited-subset yes never overrides a full-packet no. A yes in both views
    still does not establish completeness, correctness, or authorization.
    """
    if fingerprint(sealed) != expected_sha:
        raise ValueError("private freeze digest mismatch")
    pool = qa.projection(record, query["question_date"])
    keys = [s["id"] for s in sealed["sources"]]
    if not set(keys) <= set(pool):
        raise ValueError("source no longer visible")
    original = qa.prompt(qa.ANSWER, query, [pool[k] for k in keys])
    if freeze(query, record, keys, original, sealed["raw"]) != sealed:
        raise ValueError("frozen input replay mismatch")
    p = reader.proposal(sealed["raw"], keys)
    result = dict(freeze_sha256=expected_sha, proposal_status=p["status"],
                  full="not_applicable", cited="not_applicable",
                  logical_requests=0, classifier_attempts=0,
                  formal_gate=False, qa_accuracy=None, delivery_authorized=False)
    if p["status"] != "hypothesis":
        return result

    # Render as-of explicitly: the old probe's question field has no date slot.
    q = support.canonical({"question": query["question"], "as_of": query["question_date"]})
    cited = set(p["cited"])
    cache = {}
    for view in ("full", "cited"):
        evidence = tuple(support.canonical({"ordinal": s["ordinal"], "date": s["date"], "text": s["text"]})
                         for s in sealed["sources"] if view == "full" or s["id"] in cited)
        payload = dict(question=q, evidence=evidence, answer=p["private_answer"])
        support.payload(payload, support.AXIS)
        digest = fingerprint(payload)
        result["logical_requests"] += 1
        if digest not in cache:
            result["classifier_attempts"] += 1
            try:
                yes, status = classify(payload, support.AXIS)
            except ValueError as exc:
                if str(exc) != "calibration allowance exceeded":
                    raise
                yes, status = None, "blocked"
            cache[digest] = ("yes" if yes else "no") if status == "valid" and type(yes) is bool else "unresolved"
        result[view] = cache[digest]
    return result
