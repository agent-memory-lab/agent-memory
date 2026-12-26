"""R12-K blind retrieval/Reader comparison kernel, not a production delivery.

The semantic ranker and optional same-pool reranker are injected. Their
implementations, costs, pinned weights and cohort seal need separate validation.
No evaluator inputs, hidden answer coordinates or question-type routing.
"""
from collections import Counter
from fractions import Fraction
from time import perf_counter

from . import v8_active_qa as qa
from . import v8_matched_qa as matched
from . import v8_reader_diagnostic as probe

DEPTH = 64
BUDGETS = (256, 512, 1024)
ARMS = ("bm25", "e5", "rrf", "reranked")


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


def plan_case(query, record, count, semantic_rank, *, rerank=None, limit=1024):
    """Use one visible history, frozen candidate cap and exact full prompt meter.

    The same-pool comparison is RRF versus a permutation of its exact top-64.
    Standalone lexical and semantic discovery can retrieve different candidates.
    Ranker timing is separate from packing and Reader timing. Shared work is
    charged logically to each arm that needs it, not to standalone E5 or BM25.
    """
    if (set(query) != {"case_id", "question", "question_date"}
            or query["case_id"] != record.get("case_id")
            or type(limit) is not int or limit not in BUDGETS):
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
        keys = () if empty_over else qa.pack(query, pool, ranked, tokens, limit)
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
    return plans, requests


def run_case(query, record, count, predict, physical, semantic_rank, *,
             rerank=None, limit=1024, reverse=False, max_calls=200):
    """Freeze all packets before generation and execute identical Reader grammar.

    A missing packet consumes zero Reader calls and is not a correct refusal.
    Receipt mismatches stop immediately without automatic retry. Returned
    private proposals require independent sealing, scoring and semantic review.
    """
    plans, requests = plan_case(query, record, count, semantic_rank,
                                rerank=rerank, limit=limit)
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
