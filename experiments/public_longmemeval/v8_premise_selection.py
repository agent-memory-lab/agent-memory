"""R12-N3b: question-only planning and matched raw evidence selection.

Experimental private QA proposals only; no new delivery authority.
Use the same pinned Reader, native guard, original source texts and budget.
The plan is frozen before either arm; the control pays the same logical
planning cost but ignores the plan. Identical packets share one physical read.
"""
from copy import deepcopy
from hashlib import sha256
from time import perf_counter

from . import v8_active_qa as qa
from . import v8_premise_shadow as shadow

PLAN = ("List distinct facts needed to answer the question, not answers. "
        "Include each operand, entity, time and exception required. "
        "One line per fact: subject|attribute or event|time or condition. "
        "Use - if no extra condition. No numbering, no commentary.")


COMPACT_PLAN = ("Needed facts only. Lines: subject|fact or event|condition. "
                "Omit the last field only if no extra condition. "
                "= repeats the preceding subject only. Keep each operand, "
                "time, negation and exception. No answers or commentary.")


def parse_plan(raw):
    if type(raw) is not str or qa.CONTROL.search(raw):
        raise ValueError("invalid planner output")
    rows = []
    for line in raw.strip().splitlines():
        fields = [x.strip() for x in line.split("|")]
        if len(fields) != 3:
            raise ValueError("invalid planner line")
        rows.append(dict(zip(shadow.FIELDS, (f"p{len(rows)+1}", *fields), strict=True)))
    return shadow.validate_plan(rows)


def parse_compact_plan(raw):
    """Expand explicit subject reuse; never inherit a previous qualifier.

    Omitting a condition means no extra condition in this hypothesis, not
    proof that the question has none. Do not repair malformed rows.
    """
    if type(raw) is not str or qa.CONTROL.search(raw):
        raise ValueError("invalid compact planner output")
    rows, previous = [], None
    for line in raw.strip().splitlines():
        fields = [x.strip() for x in line.split("|")]
        if len(fields) not in (2, 3) or not all(fields):
            raise ValueError("invalid compact planner line")
        subject, attribute = fields[:2]
        if subject == "=":
            if previous is None:
                raise ValueError("compact subject reuse without antecedent")
            subject = previous
        if subject == "-" or attribute in ("=", "-"):
            raise ValueError("missing compact subject or fact")
        qualifiers = fields[2] if len(fields) == 3 else "-"
        if qualifiers == "=":
            raise ValueError("compact qualifier inheritance is forbidden")
        rows.append(dict(zip(shadow.FIELDS,
                             (f"p{len(rows)+1}", subject, attribute, qualifiers),
                             strict=True)))
        previous = subject
    return shadow.validate_plan(rows)


def question_plan(query, count, predict, *, planner_format="legacy"):
    """Question/date only. Malformed or truncated output is not a valid plan."""
    started = perf_counter()
    formats = {"legacy": (PLAN, parse_plan),
               "compact": (COMPACT_PLAN, parse_compact_plan)}
    if planner_format not in formats:
        raise ValueError("unknown planner format")
    instruction, parser = formats[planner_format]
    prompt = qa.prompt(instruction, query, ())
    n = count(prompt)
    if type(n) is not int or not 0 < n <= qa.INPUT:
        return None, dict(calls=0, input=0, output=0, status="over_budget",
                          ms=round(1000*(perf_counter()-started), 3))
    raw, inp, out = predict(prompt)
    if (type(inp) is not int or inp != n or type(out) is not int
            or not 0 <= out <= qa.OUTPUT):
        raise ValueError("invalid planner physical receipt")
    plan = None
    try:
        # The pinned adapter maps non-stop output to INVALID.
        plan = shadow.plan(query["question"], query["question_date"],
                           lambda _: parser(raw))
    except ValueError:
        pass
    return plan, dict(calls=1, input=inp, output=out,
                      status="valid" if plan else "invalid",
                      prompt_sha256=sha256(prompt.encode()).hexdigest(),
                      ms=round(1000*(perf_counter()-started), 3))


def premise_order(query, pool, plan):
    """Round-robin original and premise rankings; never access unseen history.

    Separate lanes prevent a high-frequency operand from monopolizing the
    top ranks. The original question lane remains present. Not a proof that
    all premises fit, nor a semantic relevance or supersession guarantee.
    """
    visible = list(pool.values())
    original = qa.bm25(query["question"], visible, 64)
    if plan is None:
        return tuple(original)
    premises = shadow.bound_plan(query["question"], query["question_date"], plan)
    searches = [query["question"]]
    for p in premises:
        search = " ".join(p[k] for k in ("subject", "attribute", "qualifiers") if p[k] != "-")
        if search not in searches:
            searches.append(search)
    lanes = [original, *(qa.bm25(s, visible, 64) for s in searches[1:])]
    seen, order = set(), []
    for i in range(max(map(len, lanes), default=0)):
        for lane in lanes:
            if i < len(lane) and lane[i] not in seen:
                key = lane[i]
                if key not in pool:
                    raise ValueError("rank outside visible pool")
                seen.add(key)
                order.append(key)
    return tuple(order)


async def run_pair(query, pool, count, predict, *, guided_first=False, freeze_plan=None,
                   planner_format="legacy"):
    """One shared plan plus at most two guarded raw Reader calls.

    Both logical arms include planner usage. For identical packed evidence,
    share one physical Reader result and explicitly mark the shared timing.
    Keep raw proposals private; this is not calibrated evaluation.
    """
    plan, receipt = question_plan(query, count, predict, planner_format=planner_format)
    if freeze_plan is not None:
        freeze_plan(deepcopy(plan), deepcopy(receipt))
    started = perf_counter()
    baseline = tuple(qa.bm25(query["question"], list(pool.values()), 64))
    guided = premise_order(query, pool, plan)
    packets = [qa.pack(query, pool, order, count, qa.INPUT)
               for order in (baseline, guided)]
    ranking_ms = round(1000*(perf_counter()-started), 3)
    orders = dict(control=baseline, guided=guided)
    names = ("guided", "control") if guided_first else ("control", "guided")
    arms = {}
    for name in names:
        if arms and packets[0] == packets[1]:
            arms[name] = deepcopy(next(iter(arms.values())))
        else:
            arms[name] = await qa.run_arm("bm25_full", query, pool, count, predict,
                                         initial_order=orders[name])
    shared = packets[0] == packets[1]
    physical_arms = [arms[names[0]]] if shared else list(arms.values())
    meters = ("calls", "input", "output")
    physical = {k: receipt[k] + sum(a[k] for a in physical_arms) for k in meters}
    logical = {name: {k: receipt[k]+a[k] for k in meters} for name, a in arms.items()}
    if physical["calls"] > 3 or any(v["calls"] > 2 for v in logical.values()):
        raise ValueError("matched planning allowance exceeded")
    return dict(plan=plan, planner=receipt, arms=arms, shared_reader=shared,
                ranking_ms=ranking_ms, physical=physical, logical=logical,
                formal_gate=False, delivery_authorized=False)
