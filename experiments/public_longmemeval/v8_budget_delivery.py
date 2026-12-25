"""Exploratory Reader fallback for empty, over-budget packets only."""
from hashlib import sha256

from .v8_budget_portfolio import choose, _coverage, _requirements
from .v8_budget_windows import windows


def rescue(question, date, ids, source, count, packet_text, trace, *, required_spans=()):
    required = _requirements(required_spans)
    if required:
        trace.update(required_span_count=len(required), required_span_covered=0)
    def measure(spans):
        return count(packet_text(question, date, spans, source))

    def blocked(status="over_budget"):
        trace["outcome"] = status
        return [], None, status

    if not ids or len(ids) > 8 or len(set(ids)) != len(ids):
        raise ValueError("invalid rescue pool")
    if any(key not in ids or end > len(source[key].text)
           for key, _, end in required):
        trace["required_span_failure"] = "outside_pool"
        return blocked()
    try:
        trace["shell"] = measure([])
        trace["min_whole"] = min(measure([[key, 0, len(source[key].text)]]) for key in ids)
    except ValueError as exc:
        if str(exc) != "reserved control token in prompt":
            raise
        return blocked("unsafe_input")
    if trace.get("dependent_ids"):
        # A leading exception with an unresolved antecedent needs the original group.
        return blocked()
    options = []
    for key in ids:
        text = source[key].text
        local = tuple((a, b) for k, a, b in required if k == key)
        for left, right in windows(question, text, required=local):
            options.append((key, left, right, text[left:right]))
    trace["options"] = len(options)
    spans = choose(question, options, measure, cap=256, required_spans=required)
    if not spans:
        return blocked()
    allowed = {item[:3] for item in options}
    if any(tuple(span) not in allowed for span in spans):
        raise ValueError("unknown source window")
    if required:
        covered = frozenset().union(*(_coverage(span, required) for span in spans))
        trace["required_span_covered"] = len(covered)
        if len(covered) != len(required):
            return blocked()
    selected = {key for key, _, _ in spans}
    # This diagnostic replaces broad mandatory groups with a query-ranked subset.
    # Expose every omitted update for review. Never assert semantic sufficiency.
    trace["omitted_updates"] = len(set(trace.get("update_ids", ())) - selected)
    rendered = packet_text(question, date, spans, source)
    tokens = count(rendered)
    if not 0 < tokens == measure(spans) <= 256:
        raise ValueError("rescue metering drift")
    trace.update(outcome="ready", selected=len(spans), tokens=tokens,
                 compressed=sum(a != 0 or b != len(source[k].text) for k, a, b in spans))
    return spans, rendered, "ready"


def install(source):
    """Adapt only the byte-pinned diagnostic. Leave the production packer intact."""
    if sha256(source.encode()).hexdigest() != "58b8f9c8b9b0c4e65baccb90501d712e1cbc8d91db67f77c5717d1427b4147f9":
        raise ValueError("QA harness changed")
    edits = [
        ("async def pack(query, record, ids, count):",
         "async def pack(query, record, ids, count, trace=None):"),
        ("input_budget=INPUT, item_limit=DEPTH)", "input_budget=INPUT, item_limit=DEPTH, diagnostics=trace)"),
        ("            if not spans:", '''            if not spans and packet.status == "over_budget":
                from .v8_budget_delivery import rescue
                return rescue(question, date, ids, source, count, packet_text,
                              trace if trace is not None else {})
            if not spans:'''),
        ("                spans, rendered, status = await pack(query,record,ids,count)",
         '''                trace = {}
                spans, rendered, status = await pack(query,record,ids,count,trace)
                if "outcome" in trace:
                    summary = {k: len(v) if isinstance(v, list) else v for k,v in trace.items()}
                    print("BUDGET_PLAN", json.dumps(dict(summary, case_id=query["case_id"], arm=arm)),
                          flush=True)'''),
    ]
    for old, new in edits:
        if source.count(old) != 1:
            raise ValueError("unexpected QA hook")
        source = source.replace(old, new)
    return source
