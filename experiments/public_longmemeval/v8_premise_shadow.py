"""R12 shadow review of frozen matched proposals (opt-in, no delivery authority).

The independent planner sees only the question and its as-of time. The
verifier sees the frozen answer and every actually sent source, not gold,
policy, prior stop reason or judge verdict. Exact spans bind a verifier's
assessment to input bytes; they do not prove semantic entailment.
No model backend, persistence, dispatch or production policy is added here.
"""
from hashlib import sha256
import json

from . import v8_active_qa as qa
from . import v8_matched_qa as matched

STATES = ("supported", "missing", "conflict", "unknown")
FIELDS = ("id", "subject", "attribute", "qualifiers")


def fingerprint(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _text(value, maximum):
    return (type(value) is str and bool(value.strip()) and len(value) <= maximum
            and not qa.CONTROL.search(value))


def plan(question, date, planner):
    """Call an independently supplied planner with question-only data.

    Its output is a hypothesis about requirements, not a completeness proof.
    Freeze the same returned plan for all arms before examining proposals.
    The caller owns model identity, budgets, and physical usage accounting.
    """
    if not _text(question, 4096) or not _text(date, 128):
        raise ValueError("invalid shadow question")
    query = {"question": question, "date": date}
    payload = dict(schema="v8-premise-plan/1", query_sha256=fingerprint(query),
                   premises=validate_plan(planner(dict(query))))
    return dict(payload, plan_sha256=fingerprint(payload))


def bound_plan(question, date, envelope):
    """Check question/date and plan contents against a frozen receipt.

    This is consistency binding, not planner authentication or proof of
    completeness. A trusted host must pin the receipt before answer generation.
    """
    if not _text(question, 4096) or not _text(date, 128):
        raise ValueError("invalid shadow question")
    if (type(envelope) is not dict or set(envelope) !=
            {"schema", "query_sha256", "premises", "plan_sha256"}
            or envelope["schema"] != "v8-premise-plan/1"
            or envelope["query_sha256"] != fingerprint({"question": question, "date": date})):
        raise ValueError("shadow plan query mismatch")
    payload = dict(schema=envelope["schema"], query_sha256=envelope["query_sha256"],
                   premises=validate_plan(envelope["premises"]))
    if envelope["plan_sha256"] != fingerprint(payload):
        raise ValueError("shadow plan digest mismatch")
    return payload["premises"]


def validate_plan(rows):
    if type(rows) is not list or not 1 <= len(rows) <= 16:
        raise ValueError("invalid shadow plan")
    for row in rows:
        if (type(row) is not dict or set(row) != set(FIELDS)
                or not all(_text(row[k], 512 if k != "id" else 64) for k in FIELDS)):
            raise ValueError("invalid shadow premise")
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError("duplicate shadow premise")
    return [dict(r) for r in rows]


def request(policy, query, pool, arm, premises):
    """Reconstruct exactly the original ANSWER prompt before shadow review.

    The caller must already have validated the full seal and rebuilt the blind
    visible projection at the frozen question date. A missing proposal is not
    a successful review. No initial, unsent, or future record is added.
    """
    planned = bound_plan(query["question"], query["question_date"], premises)
    matched.validate_arm(policy, arm, set(pool))
    proposal = arm["proposal"]
    if proposal is None or proposal["status"] != "hypothesis":
        return None
    ids = arm["sent"]
    sent = [pool[k] for k in ids]
    if any(r.source_id != k for r, k in zip(sent, ids, strict=True)):
        raise ValueError("shadow source identity mismatch")
    original = qa.prompt(qa.ANSWER, query, sent)
    if sha256(original.encode()).hexdigest() != arm["dispatches"][-1]["prompt_sha256"]:
        raise ValueError("shadow prompt drift")
    if not _text(proposal["private_answer"], 8192):
        raise ValueError("invalid shadow proposal")
    sources = []
    for key, row in zip(ids, sent, strict=True):
        source = dict(id=key, date=row.occurred_at, text=row.text)
        sources.append(dict(source, revision=fingerprint(source)))
    return dict(schema="v8-premise-shadow/1", question=query["question"],
                date=query["question_date"], answer=proposal["private_answer"],
                cited=list(proposal["cited"]), premises=planned,
                plan_sha256=premises["plan_sha256"],
                sources=sources)


def validate_report(req, report):
    """Return redacted structural diagnostics, never authorize an answer.

    Every planned premise must have one explicit disposition. Offsets index
    Unicode code points in the exact sent text. A counterexample cannot be
    silently dropped by declaring the same premise supported.
    """
    if (type(report) is not dict or set(report) != {"request_sha256", "premises"}
            or report["request_sha256"] != fingerprint(req)):
        raise ValueError("shadow report binding mismatch")
    rows = report["premises"]
    expected = {p["id"] for p in req["premises"]}
    if (type(rows) is not list or len(rows) != len(expected)
            or any(type(r) is not dict or set(r) != {"id", "state", "spans"}
                   or type(r["id"]) is not str for r in rows)
            or {r["id"] for r in rows} != expected):
        raise ValueError("incomplete shadow report")
    sources = {r["id"]: r for r in req["sources"]}
    cited = set(req["cited"])
    counts = dict.fromkeys(STATES, 0)
    citation_gap = 0
    for row in rows:
        state, spans = row["state"], row["spans"]
        if state not in STATES or type(spans) is not list or len(spans) > 24:
            raise ValueError("invalid shadow disposition")
        positive, negative, seen = set(), set(), set()
        for span in spans:
            if (type(span) is not dict or set(span) !=
                    {"source", "revision", "start", "end", "quote", "relation"}
                    or type(span["source"]) is not str
                    or span["relation"] not in ("support", "counter")):
                raise ValueError("invalid shadow span")
            source = sources.get(span["source"])
            a, b = span["start"], span["end"]
            if (source is None or span["revision"] != source["revision"]
                    or type(a) is not int or type(b) is not int
                    or not 0 <= a < b <= len(source["text"])
                    or span["quote"] != source["text"][a:b]
                    or not _text(span["quote"], 4096)):
                raise ValueError("unbound shadow span")
            key = (span["source"], a, b)
            if key in seen:
                raise ValueError("duplicate shadow span")
            seen.add(key)
            (positive if span["relation"] == "support" else negative).add(span["source"])
        if state == "supported" and (not positive or negative):
            raise ValueError("unsupported shadow disposition")
        if state == "conflict" and not negative:
            raise ValueError("unbound shadow conflict")
        if negative and state != "conflict":
            raise ValueError("counterevidence not resolved")
        counts[state] += 1
        if state == "supported" and not positive <= cited:
            citation_gap += 1
    return dict(request_sha256=fingerprint(req), counts=counts,
                all_planned_supported=counts["supported"] == len(expected),
                citation_gap=citation_gap, formal_gate=False,
                entailment_verified=False, delivery_authorized=False)


def inspect_arm(policy, query, pool, arm, premises, verifier):
    """Injected shadow callback; no original arm mutation or delivery."""
    req = request(policy, query, pool, arm, premises)
    if req is None:
        return None
    # Freeze input digest before invoking an untrusted callback.
    wire = json.dumps(req, ensure_ascii=False, sort_keys=True, allow_nan=False)
    report = verifier(json.loads(wire))
    return validate_report(req, report)


def strict_diagnostic(row, policy, channel="delivery"):
    """Keep old judge yes/no intact, but require the expected answer status.

    Only for redacted, independently scored rows. This is not a calibrated
    judge or a semantic-support measure. A known wrong answer state is a
    failure even when its semantic verdict is unresolved; otherwise preserve
    unresolved and no_delivery, consistent with the matched QA scorer.
    """
    if channel not in ("proposal", "delivery"):
        raise ValueError("unknown shadow score channel")
    arm = row["arms"][policy]
    verdict = arm[channel + "_verdict"]
    if verdict not in ("yes", "no", "unresolved", "no_delivery"):
        raise ValueError("unknown shadow score verdict")
    if verdict == "no_delivery":
        return verdict
    expected = "abstain" if row["abstain"] else "hypothesis"
    return verdict if arm[channel + "_status"] == expected else "no"

def validate_relations(req, report):
    """N3 opt-in evidence relation review; state is derived, never trusted.

    Review every sent source for each planned premise. Missing is local to
    this visible evidence, not proof of absence from memory. Relations are
    model hypotheses; exact spans do not establish semantic truth.
    """
    if (type(report) is not dict or set(report) != {"request_sha256", "premises"}
            or report["request_sha256"] != fingerprint(req)):
        raise ValueError("relation report binding mismatch")
    rows = report["premises"]
    expected = {p["id"] for p in req["premises"]}
    if (type(rows) is not list or len(rows) != len(expected)
            or any(type(r) is not dict or set(r) != {"id", "relations"}
                   or type(r["id"]) is not str for r in rows)
            or {r["id"] for r in rows} != expected):
        raise ValueError("incomplete relation report")
    sources = {r["id"]: r for r in req["sources"]}
    results, counts = [], dict.fromkeys(STATES, 0)
    for row in rows:
        spans = row["relations"]
        if type(spans) is not list or len(spans) > 24:
            raise ValueError("invalid relation list")
        groups = {k: set() for k in ("support", "counter", "irrelevant", "uncertain")}
        seen = set()
        for span in spans:
            if (type(span) is not dict or set(span) !=
                    {"source", "revision", "start", "end", "quote", "relation"}
                    or type(span["source"]) is not str
                    or span["relation"] not in groups):
                raise ValueError("invalid relation span")
            source = sources.get(span["source"])
            a, b = span["start"], span["end"]
            if (source is None or span["revision"] != source["revision"]
                    or type(a) is not int or type(b) is not int
                    or not 0 <= a < b <= len(source["text"])
                    or span["quote"] != source["text"][a:b]
                    or not _text(span["quote"], 4096)):
                raise ValueError("unbound relation span")
            key = (span["source"], a, b)
            if key in seen:
                raise ValueError("duplicate relation span")
            seen.add(key)
            groups[span["relation"]].add(span["source"])
        covered = set().union(*groups.values())
        if covered != set(sources):
            raise ValueError("unreviewed sent source")
        # A counter is not erased by uncertainty or by another support.
        # No date-order heuristic may resolve an explicit counter.
        if groups["counter"]:
            state = "conflict"
        elif not sources or groups["uncertain"]:
            state = "unknown"
        elif groups["support"]:
            state = "supported"
        else:
            state = "missing"
        counts[state] += 1
        results.append(dict(id=row["id"], state=state,
                            relations={k: sorted(v) for k, v in groups.items()},
                            citation_gap=not groups["support"] <= set(req["cited"])))
    return dict(request_sha256=fingerprint(req), counts=counts, premises=results,
                all_planned_supported=counts["supported"] == len(expected),
                formal_gate=False, entailment_verified=False, delivery_authorized=False)


def inspect_relations(policy, query, pool, arm, premises, verifier):
    """Use the exact original ANSWER input; do not modify the frozen arm."""
    req = request(policy, query, pool, arm, premises)
    if req is None:
        return None
    wire = json.dumps(req, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return validate_relations(req, verifier(json.loads(wire)))
