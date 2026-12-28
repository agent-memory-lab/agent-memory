"""R12-Q: experimental zero-model joint packing on one frozen visible pool.

Lexical coverage is a surrogate, not semantic sufficiency. No evaluator
labels, inferred truth, model calls, source mutation or delivery authority.
Use full native prompt counts for every feasible trial, never truncate.
"""
from collections import Counter
from fractions import Fraction
import re

from . import v8_active_qa as qa

MAX_TRIALS = 512
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_STOP = frozenset("a an the i me my you your we our is was were are do did does "
                  "what which how who whom whose when where why of to in on at for "
                  "and or with from be been have has had it this that".split())


def _terms(text):
    return set(_WORD.findall(text.casefold())) - _STOP


def compare(query, pool, ranked, count, limit):
    """Return control and joint packets plus bounded search diagnostics.

    Preserve candidate identity and BM25 order within each rendered packet.
    Compare a deterministic marginal-coverage search with the unchanged
    control; neither lexical objective nor its fallback is a quality gate.
    """
    ranked = tuple(ranked)
    if (type(limit) is not int or limit <= 0 or len(ranked) > 64
            or len(set(ranked)) != len(ranked) or any(k not in pool for k in ranked)):
        raise ValueError("invalid frozen pool or budget")
    rank = {key: i for i, key in enumerate(ranked)}
    cache = {}

    def cost(keys):
        keys = tuple(keys)
        if keys not in cache:
            n = count(qa.prompt(qa.ANSWER, query, [pool[k] for k in keys]))
            if type(n) is not int or n <= 0:
                raise ValueError("invalid native prompt count")
            cache[keys] = n
        return cache[keys]

    # Reuse the same whole-turn, 24-item, 4096-character baseline contract.
    empty = cost(())
    control = qa.pack(query, pool, ranked, lambda p: _checked_count(count, p), limit)
    if empty > limit:
        # Even the question alone is too large; no model dispatch.
        return dict(control=(), joint=(), control_tokens=empty, joint_tokens=empty,
                    trials=0, stop="template_over_budget")
    if cost(control) > limit:
        raise ValueError("control budget drift")

    q = _terms(query["question"])
    features = {k: _terms(pool[k].text) & q for k in ranked}
    df = Counter(term for terms in features.values() for term in terms)
    weights = {t: 1 + len(ranked) // (1 + df[t]) for t in q}
    # Reward distinct question terms; a small secondary session-term bonus
    # retains opportunities for complementary turns across sessions. This
    # is not an entity, temporal, contradiction or completeness proof.
    def score(keys):
        terms = set()
        session_terms = set()
        for k in keys:
            terms.update(features[k])
            session = k.rsplit(".t", 1)[0]
            session_terms.update((session, t) for t in features[k])
        return 8 * sum(weights[t] for t in terms) + len(session_terms)

    best = control
    chosen = ()
    trials = 0
    stop = "no_gain"
    while len(chosen) < 24 and trials < MAX_TRIALS:
        current_score, current_cost = score(chosen), cost(chosen)
        options = []
        for k in ranked:
            if k in chosen or len(pool[k].text) > 4096 or not features[k]:
                continue
            trial = tuple(sorted((*chosen, k), key=rank.__getitem__))
            gain = score(trial) - current_score
            if gain <= 0:
                continue
            if trials == MAX_TRIALS:
                break
            trials += 1
            n = cost(trial)
            if n > limit:
                continue
            options.append((Fraction(gain, max(1, n-current_cost)), gain,
                            -n, -rank[k], trial))
        if not options:
            break
        chosen = max(options)[-1]
        if (score(chosen), -cost(chosen)) > (score(best), -cost(best)):
            best = chosen
    if trials == MAX_TRIALS:
        stop = "trial_cap"
    elif len(chosen) == 24:
        stop = "item_cap"
    return dict(control=control, joint=best, control_tokens=cost(control),
                joint_tokens=cost(best), trials=trials, stop=stop)


def _checked_count(count, prompt):
    n = count(prompt)
    if type(n) is not int or n <= 0:
        raise ValueError("invalid native prompt count")
    return n


def orders(query, record, count, limit):
    """Actual blind QA projection and fixed BM25 Top-64; no label input."""
    if query["case_id"] != record["case_id"]:
        raise ValueError("case mismatch")
    pool = qa.projection(record, query["question_date"])
    ranked = tuple(qa.bm25(query["question"], [pool[k] for k in sorted(pool)], 64))
    return pool, ranked, compare(query, pool, ranked, count, limit)
