"""R12-K blind retrieval/Reader comparison kernel, not a production delivery.

The semantic ranker and optional same-pool reranker are injected. Their
implementations, costs, pinned weights and cohort seal need separate validation.
No evaluator inputs, hidden answer coordinates or question-type routing.
"""
from collections import Counter
from fractions import Fraction
import re
from time import perf_counter

from . import v8_active_qa as qa
from . import v8_matched_qa as matched
from . import v8_reader_diagnostic as probe

DEPTH = 64
BUDGETS = (256, 512, 1024)
ARMS = ("bm25", "e5", "rrf", "reranked")
RELATED_ARMS = ("bm25", "relational")


def checked_rank(values, allowed, *, exact=False):
    keys = tuple(values)
    if (len(keys) > DEPTH or any(type(k) is not str for k in keys)
            or len(set(keys)) != len(keys) or not set(keys) <= set(allowed)
            or (exact and set(keys) != set(allowed))):
        raise ValueError("invalid or out-of-pool ranking")
    return keys


def fuse(lexical, semantic):
    scores = {}
    for rank in (lexical, semantic):
        for i, key in enumerate(rank, 1):
            scores[key] = scores.get(key, 0) + Fraction(1, 60 + i)
    return tuple(sorted(scores, key=lambda k: (-scores[k], k))[:DEPTH])


def relational_pack(query, record, pool, order, count, limit):
    """Prefer one original adjacent user/assistant pair per ranked seed.

    Only the caller's visible projection is eligible. Never bridge a missing
    occurrence or a session boundary. Adjacency is context, not entailment.
    Admit pairs atomically or fall back to the original seed. Existing
    evidence is never removed during a packing pass.
    """
    pairs = {}
    seen = set()
    for session in record["sessions"]:
        source = session["source_id"]
        if source in seen:
            raise ValueError("ambiguous session identity")
        seen.add(source)
        turns = session["turns"]
        for i in range(len(turns) - 1):
            if (turns[i]["role"], turns[i + 1]["role"]) != ("user", "assistant"):
                continue
            left, right = f"{source}.t{i:04d}", f"{source}.t{i + 1:04d}"
            if left in pool and right in pool:
                pairs[left] = pairs[right] = (left, right)

    chosen = []

    def fits(trial):
        return (len(trial) <= 24
                and all(len(pool[k].text) <= 4096 for k in trial)
                and count(qa.prompt(qa.ANSWER, query, [pool[k] for k in trial])) <= limit)

    for seed in checked_rank(order, pool):
        if len(chosen) >= 24:
            break
        if seed in chosen or len(pool[seed].text) > 4096:
            continue
        pair = pairs.get(seed)
        if pair:
            left, right = pair
            partner = right if seed == left else left
            if partner in chosen:
                pos = chosen.index(partner) + int(seed == right)
                trial = chosen[:pos] + [seed] + chosen[pos:]
            else:
                trial = chosen + [left, right]
            if fits(trial):
                chosen = trial
                continue
        if fits(chosen + [seed]):
            chosen.append(seed)
    return tuple(chosen)


def relation_delta(plans):
    control, related = plans["bm25"]["packet"], plans["relational"]["packet"]
    return dict(added=[k for k in related if k not in control],
                displaced=[k for k in control if k not in related])


def plan_case(query, record, count, semantic_rank, *, rerank=None, limit=1024,
              relational=False):
    """Use one visible history, frozen candidate cap and exact full prompt meter.

    The same-pool comparison is RRF versus a permutation of its exact top-64.
    Standalone lexical and semantic discovery can retrieve different candidates.
    Ranker timing is separate from packing and Reader timing. Shared work is
    charged logically to each arm that needs it, not to standalone E5 or BM25.
    """
    if (set(query) != {"case_id", "question", "question_date"}
            or query["case_id"] != record.get("case_id")
            or type(limit) is not int or limit not in BUDGETS
            or type(relational) is not bool
            or (relational and (rerank is not None or semantic_rank is not None))):
        raise ValueError("invalid blind case or input budget")

    def tokens(prompt):
        n = count(prompt)
        if type(n) is not int or n <= 0:
            raise ValueError("invalid tokenizer count")
        return n

    t = perf_counter()
    pool = qa.projection(record, query["question_date"])
    visible = tuple(pool[k] for k in sorted(pool))
    projection_ms = 1000 * (perf_counter() - t)
    t = perf_counter()
    lexical = checked_rank(qa.bm25(query["question"], visible, DEPTH), pool)
    lexical_ms = 1000 * (perf_counter() - t)
    if relational:
        rankings = dict(bm25=lexical, relational=lexical)
        costs = dict(bm25=lexical_ms, relational=lexical_ms)
    else:
        t = perf_counter()
        semantic = checked_rank(semantic_rank(query["question"], visible, DEPTH), pool) if visible else ()
        semantic_ms = 1000 * (perf_counter() - t)
        t = perf_counter()
        hybrid = fuse(lexical, semantic)
        fusion_ms = 1000 * (perf_counter() - t)
        rankings = dict(bm25=lexical, e5=semantic, rrf=hybrid)
        costs = dict(bm25=lexical_ms, e5=semantic_ms,
                     rrf=lexical_ms + semantic_ms + fusion_ms)
        if rerank is not None:
            t = perf_counter()
            rankings["reranked"] = checked_rank(
                rerank(query["question"], tuple(pool[k] for k in hybrid)), hybrid,
                exact=True) if hybrid else ()
            costs["reranked"] = costs["rrf"] + 1000 * (perf_counter() - t)

    plans, requests = {}, {}
    empty_over = tokens(qa.prompt(qa.ANSWER, query, [])) > limit
    for name, ranked in rankings.items():
        t = perf_counter()
        if empty_over:
            keys = ()
        elif name == "relational":
            keys = relational_pack(query, record, pool, ranked, tokens, limit)
        else:
            keys = qa.pack(query, pool, ranked, tokens, limit)
        prompt = qa.prompt(qa.ANSWER, query, [pool[k] for k in keys])
        inp = tokens(prompt)
        if keys and inp > limit:
            raise ValueError("final packet exceeds budget")
        status = "ready" if keys else ("over_budget" if empty_over or ranked else "no_evidence")
        plans[name] = dict(ranked=list(ranked), packet=list(keys), packet_status=status,
                           prompt_tokens=inp, retrieval_ms=projection_ms + costs[name],
                           pack_ms=1000 * (perf_counter() - t))
        if keys:
            requests[name] = (prompt, inp)
    if relational:
        plans["relational"]["delta"] = relation_delta(plans)
    return plans, requests


def run_case(query, record, count, predict, physical, semantic_rank, *,
             rerank=None, limit=1024, reverse=False, max_calls=200, relational=False):
    """Freeze all packets before generation and execute identical Reader grammar.

    A missing packet consumes zero Reader calls and is not a correct refusal.
    Receipt mismatches stop immediately without automatic retry. Returned
    private proposals require independent sealing, scoring and semantic review.
    """
    plans, requests = plan_case(query, record, count, semantic_rank,
                                rerank=rerank, limit=limit, relational=relational)
    need = matched.require
    need(type(max_calls) is int and 0 <= max_calls <= 200
         and all(type(physical.get(k, 0)) is int and physical.get(k, 0) >= 0
                 for k in matched.METERS)
         and physical.get("calls", 0) + len(requests) <= max_calls)
    names = tuple(requests)
    if reverse:
        names = names[::-1]
    total = Counter()
    for name in names:
        prompt, expected = requests[name]
        before = {k: physical.get(k, 0) for k in matched.METERS}
        t = perf_counter()
        raw, inp, out = predict(prompt)
        elapsed = 1000 * (perf_counter() - t)
        need(type(raw) is str and type(inp) is int and inp == expected
             and type(out) is int and 0 <= out <= qa.OUTPUT
             and {k: physical.get(k, 0) - before[k] for k in matched.METERS}
             == dict(calls=1, input=inp, output=out))
        proposal = dict(probe.proposal(raw, plans[name]["packet"]),
                        calls=1, input=inp, output=out, ms=elapsed,
                        prompt_sha256=probe.digest(prompt), response_sha256=probe.digest(raw))
        matched.answer_fields(proposal, set(plans[name]["packet"]), proposal=True)
        plans[name]["proposal"] = proposal
        total.update({k: proposal[k] for k in matched.METERS})
    for name in plans:
        plans[name].setdefault("proposal", None)
    return dict(case_id=query["case_id"], input_limit=limit, arms=plans,
                delivery_status="partial", usage={k: total[k] for k in matched.METERS})


def cohort_pins(limit, with_rerank, *, relational=False):
    if (type(limit) is not int or limit not in BUDGETS or type(with_rerank) is not bool
            or type(relational) is not bool or (relational and with_rerank)):
        raise ValueError("invalid retrieval cohort configuration")
    names = RELATED_ARMS if relational else (ARMS if with_rerank else ARMS[:-1])
    schema = "v8-relational-qa/1" if relational else "v8-retrieval-qa/1"
    return dict(schema=schema, dataset=qa.DATASET_SHA256,
                revision=qa.REVISION, weight_sha=qa.WEIGHTS, template_sha=qa.TEMPLATE,
                input_limit=limit, output_limit=qa.OUTPUT,
                arms=list(names), call_limit=50 * len(names))


def validate_seal(seal, queries, corpus, count, *, limit, with_rerank=False,
                  relational=False):
    """Rebuild visible scope, lexical/fused order and complete prompt from blind inputs.

    This verifies execution receipts, not semantic ranking or answer correctness.
    Caller must independently supply the frozen development cohort and tokenizer.
    """
    need = matched.require
    pins = cohort_pins(limit, with_rerank, relational=relational)
    need(all(seal.get(k) == v for k, v in pins.items()))
    rows = seal["rows"]
    need(len(queries) == len(corpus) == len(rows) == 50
         and set(queries) == set(corpus)
         and [r["case_id"] for r in rows] == sorted(queries))
    total = Counter()
    for row in rows:
        key = row["case_id"]
        q = queries[key]
        need(set(q) == {"case_id", "question", "question_date"}
             and q["case_id"] == corpus[key]["case_id"] == key
             and row["input_limit"] == limit and row["delivery_status"] == "partial")
        pool = qa.projection(corpus[key], q["question_date"])
        arms = row["arms"]
        need(set(arms) == set(pins["arms"]))
        visible = tuple(pool[k] for k in sorted(pool))
        lexical = checked_rank(qa.bm25(q["question"], visible, DEPTH), pool)
        need(tuple(arms["bm25"]["ranked"]) == lexical)
        if relational:
            need(tuple(arms["relational"]["ranked"]) == lexical
                 and arms["relational"]["delta"] == relation_delta(arms))
        else:
            semantic = checked_rank(arms["e5"]["ranked"], pool)
            hybrid = fuse(lexical, semantic)
            need(tuple(arms["rrf"]["ranked"]) == hybrid)
            if with_rerank:
                checked_rank(arms["reranked"]["ranked"], hybrid, exact=True)

        def meter(prompt):
            n = count(prompt)
            need(type(n) is int and n > 0)
            return n

        empty_over = meter(qa.prompt(qa.ANSWER, q, [])) > limit
        case_usage = Counter()
        for name, a in arms.items():
            ranked = checked_rank(a["ranked"], pool)
            if empty_over:
                packet = ()
            elif name == "relational":
                packet = relational_pack(q, corpus[key], pool, ranked, meter, limit)
            else:
                packet = qa.pack(q, pool, ranked, meter, limit)
            need(a["packet"] == list(packet))
            prompt = qa.prompt(qa.ANSWER, q, [pool[k] for k in packet])
            inp = meter(prompt)
            status = "ready" if packet else ("over_budget" if empty_over or ranked else "no_evidence")
            need(type(a["prompt_tokens"]) is int and a["prompt_tokens"] == inp
                 and a["packet_status"] == status
                 and matched.number(a["retrieval_ms"]) and matched.number(a["pack_ms"]))
            p = a["proposal"]
            if not packet:
                need(p is None)
                continue
            need(p is not None and type(p["calls"]) is int and p["calls"] == 1
                 and type(p["input"]) is int and p["input"] == inp <= limit
                 and type(p["output"]) is int and 0 <= p["output"] <= qa.OUTPUT
                 and matched.number(p["ms"])
                 and p["prompt_sha256"] == probe.digest(prompt))
            need(type(p["response_sha256"]) is str
                 and re.fullmatch(r"[a-f0-9]{64}", p["response_sha256"]) is not None)
            matched.answer_fields(p, set(packet), proposal=True)
            case_usage.update({k: p[k] for k in matched.METERS})
        need(set(row["usage"]) == set(matched.METERS)
             and all(type(row["usage"][k]) is int and row["usage"][k] == case_usage[k]
                     for k in matched.METERS))
        total.update(case_usage)
    need(set(seal["usage"]) == set(matched.METERS)
         and all(type(seal["usage"][k]) is int and seal["usage"][k] == total[k]
                 for k in matched.METERS)
         and total["calls"] <= pins["call_limit"])
    return rows


def collect(queries, corpus, count, predict, physical, semantic_rank, *,
            rerank=None, limit=1024, progress=None, relational=False):
    """Collect all 50 blind cases with a cohort-wide cap and alternating arm order.

    No persistence or evaluation labels here. A caller must reserve a private
    output before model loading and hash the resulting validated seal.
    """
    need = matched.require
    pins = cohort_pins(limit, rerank is not None, relational=relational)
    need(len(queries) == len(corpus) == 50 and set(queries) == set(corpus)
         and all(type(physical.get(k, 0)) is int and physical.get(k, 0) == 0
                 for k in matched.METERS))
    rows = []
    for i, key in enumerate(sorted(queries)):
        need(queries[key]["case_id"] == corpus[key]["case_id"] == key)
        rows.append(run_case(queries[key], corpus[key], count, predict, physical,
                             semantic_rank, rerank=rerank, limit=limit,
                             reverse=bool(i % 2), max_calls=pins["call_limit"],
                             relational=relational))
        if progress is not None:
            progress(i + 1, {k: physical.get(k, 0) for k in matched.METERS})
    seal = dict(pins, rows=rows, usage={k: physical.get(k, 0) for k in matched.METERS})
    validate_seal(seal, queries, corpus, count, limit=limit,
                  with_rerank=rerank is not None, relational=relational)
    return seal
