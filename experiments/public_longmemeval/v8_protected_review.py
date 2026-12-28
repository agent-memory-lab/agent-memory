"""R12-R2: budgeted actual Reader relation review and paired private QA.

A compact relation is a hypothesis bound to the entire source, not a quoted
entailment span. Unreviewed sources cannot be evicted. No gold, authority,
or default policy change; a bad/over-budget review reuses the control.
"""
import json
from time import perf_counter

from . import v8_active_qa as qa
from . import v8_joint_packing as joint
from . import v8_premise_shadow as shadow
from . import v8_protected_exchange as exchange
from . import v8_source_support_capture as capture
from . import v8_source_support_replay as replay

MAX_SOURCES = 8
MAX_PREMISES = 4
REVIEW_LIMIT = qa.INPUT
ANSWER_LIMIT = capture.LIMIT
LABELS = dict(S="support", C="counter", I="irrelevant", U="uncertain")
RULE = (qa.SYSTEM + "For each complete source, classify its relation to each "
        "needed fact in listed order: S supplies relevant factual information, "
        "C explicitly corrects/rejects or conflicts with another visible value, "
        "I clearly unrelated including possible joins, U uncertain or mixed. "
        "Use C for a source containing a known counter even if it also supports. "
        "Do not infer missing values or confuse people, dates, proposals and facts. "
        "Output one line per source: number:letters (e.g. 1:SU). No other text.")


def render(request):
    body = json.dumps(dict(question=request["question"], date=request["date"],
        premises=request["premises"],
        evidence=[[i, s["date"], s["text"]]
                  for i,s in enumerate(request["sources"], 1)]),
        ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if qa.CONTROL.search(body):
        raise ValueError("reserved control token")
    return (f"<|im_start|>system\n{RULE}<|im_end|>\n<|im_start|>user\n{body}"
            "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n")


def bounded(request, count):
    """Single contiguous prefix, no truncation or hidden claims about the rest."""
    if not 1 <= len(request["premises"]) <= MAX_PREMISES:
        return None
    best = None
    for n in range(1, min(MAX_SOURCES, len(request["sources"])) + 1):
        sub = dict(request, sources=request["sources"][:n])
        if any(not shadow._text(s["text"], 4096) for s in sub["sources"]):
            break
        p = render(sub)
        size = joint._checked_count(count, p)
        if not 0 < size <= REVIEW_LIMIT:
            break
        best = sub, p, size
    return best


def decode(request, raw):
    """Bind whole-source hypotheses locally; no invented model span offsets."""
    if type(raw) is not str or qa.CONTROL.search(raw):
        raise ValueError("invalid relation output")
    lines = raw.strip().splitlines()
    sources, premises = request["sources"], request["premises"]
    if len(lines) != len(sources) or not sources:
        raise ValueError("incomplete relation output")
    matrix = []
    for i, line in enumerate(lines, 1):
        number, sep, labels = line.partition(":")
        if (sep != ":" or number != str(i) or len(labels) != len(premises)
                or any(c not in LABELS for c in labels)):
            raise ValueError("invalid relation row")
        matrix.append(labels)
    rows = []
    for j, premise in enumerate(premises):
        spans = [dict(source=s["id"], revision=s["revision"], start=0,
                      end=len(s["text"]), quote=s["text"],
                      relation=LABELS[matrix[i][j]])
                 for i,s in enumerate(sources)]
        rows.append(dict(id=premise["id"], relations=spans))
    report = dict(request_sha256=shadow.fingerprint(request), premises=rows)
    shadow.validate_relations(request, report)
    return report


def propose(query, pool, ranked, count, plan, predict, physical):
    """At most one review generation. Return explicit fallback and receipt."""
    ranked = tuple(ranked)
    base = qa.pack(query, pool, ranked, count, ANSWER_LIMIT)
    base_tokens = joint._checked_count(count, qa.prompt(
        qa.ANSWER, query, [pool[k] for k in base]))
    if base_tokens > ANSWER_LIMIT:
        return dict(control=base, packet=base, review_status="answer_over_budget",
                    classified_sources=0, unreviewed_sources=len(ranked),
                    review=None, report=None, review_raw=None, receipt=dict(calls=0,input=0,output=0,ms=0))
    fallback = dict(control=base, packet=base, classified_sources=0,
                    unreviewed_sources=len(ranked), review=None, report=None, review_raw=None)
    zero = dict(calls=0,input=0,output=0,ms=0)
    if plan is None:
        return dict(fallback, review_status="no_plan", receipt=zero)
    req = exchange.prepare(query,pool,ranked,count,ANSWER_LIMIT,plan)
    prepared = bounded(req,count)
    if prepared is None:
        return dict(fallback, review_status="over_budget_or_scope", receipt=zero)
    sub, prompt, n = prepared
    before = capture.meter(physical)
    started = perf_counter()
    raw, inp, out = predict(prompt)
    elapsed = 1000*(perf_counter()-started)
    receipt = dict(calls=1,input=inp,output=out,ms=elapsed,
                   prompt_sha256=shadow.sha256(prompt.encode()).hexdigest())
    if (type(inp) is not int or inp != n or type(out) is not int
            or not 0 <= out <= qa.OUTPUT
            or capture.delta(capture.meter(physical),before) != capture.meter(receipt)):
        raise ValueError("relation physical receipt mismatch")
    try:
        report = decode(sub,raw)
    except ValueError:
        return dict(fallback, review_status="invalid", receipt=receipt,
                    review=sub, review_raw=raw)
    ids = tuple(s["id"] for s in sub["sources"])
    result = exchange.exchange(query,pool,ranked,count,ANSWER_LIMIT,plan,req,report,
                               reviewed_ids=ids)
    return dict(result, review_status="valid", classified_sources=len(ids),
                review=sub, report=report, review_raw=raw, receipt=receipt)


def capture_case(query, record, count, predict, physical, freeze_plan, freeze_packets,
                 *, reverse=False):
    """Actual pinned Reader callback path; persist plan and packets before QA.

    Caller owns private durable checkpointing, global budget and independent
    scoring. This function never reads labels or issues a delivery authorization.
    """
    if query["case_id"] != record["case_id"]:
        raise ValueError("case mismatch")
    before = capture.meter(physical)
    planner_raw = []
    def plan_predict(p):
        response = predict(p)
        planner_raw.append(response[0])
        return response
    plan, plan_receipt = capture.plan_case(query,count,plan_predict)
    if len(planner_raw) > 1:
        raise ValueError("multiple planner calls")
    raw_plan = planner_raw[0] if planner_raw else None
    if capture.delta(capture.meter(physical),before) != capture.meter(plan_receipt):
        raise ValueError("plan receipt mismatch")
    freeze_plan(dict(case_id=query["case_id"], plan=plan, receipt=plan_receipt, planner_raw=raw_plan))
    start_pack = perf_counter()
    pool = qa.projection(record,query["question_date"])
    ranked = tuple(qa.bm25(query["question"], [pool[k] for k in sorted(pool)],64))
    decision = propose(query,pool,ranked,count,plan,predict,physical)
    decision_ms = 1000*(perf_counter()-start_pack)
    packing_ms = max(0,decision_ms-decision["receipt"]["ms"])
    # This receipt includes private input, so it must never be logged or uploaded.
    freeze_packets(dict(case_id=query["case_id"], ranked=list(ranked), decision=decision))
    result, cache = {}, {}
    names = ("protected","control") if reverse else ("control","protected")
    for name in names:
        keys = decision["control" if name=="control" else "packet"]
        p = qa.prompt(qa.ANSWER,query,[pool[k] for k in keys])
        n = joint._checked_count(count,p)
        if not keys or not 0 < n <= ANSWER_LIMIT:
            result[name] = dict(packet=list(keys), sealed=None, seal_sha=None, receipt=None)
            continue
        if p not in cache:
            old = capture.meter(physical)
            start = perf_counter()
            raw, inp, out = predict(p)
            ms = 1000*(perf_counter()-start)
            rec = dict(calls=1,input=inp,output=out,ms=ms)
            if (type(raw) is not str or type(inp) is not int or inp!=n
                    or type(out) is not int or not 0<=out<=qa.OUTPUT
                    or capture.delta(capture.meter(physical),old)!=capture.meter(rec)):
                raise ValueError("answer receipt mismatch")
            seal = replay.freeze(query,record,keys,p,raw)
            cache[p] = dict(packet=list(keys),sealed=seal,seal_sha=replay.fingerprint(seal),receipt=rec)
        result[name] = cache[p]
    usage = capture.delta(capture.meter(physical),before)
    if not 0<=usage["calls"]<=4:
        raise ValueError("per-case allowance exceeded")
    return dict(case_id=query["case_id"],plan=plan,planner=plan_receipt,
                decision=decision,ranked=list(ranked),planner_raw=raw_plan,
                packing_ms=packing_ms,decision_ms=decision_ms,arms=result,physical=usage,
                formal_gate=False,delivery_authorized=False)
