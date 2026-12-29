"""R12-R1: bounded exchange over a frozen, independently reviewed source window.

The relation review is a hypothesis, not proof. Only a source explicitly
marked irrelevant for every planned premise may be removed; unreviewed,
uncertain, supporting and counter sources are never evicted. No generation,
labels, authority or default policy change here.
"""
from hashlib import sha256
from itertools import combinations

from . import v8_active_qa as qa
from . import v8_joint_packing as joint
from . import v8_premise_shadow as shadow

MAX_TRIALS = 256
MAX_REVIEW = 24


def review_window(pool, ranked, baseline, *, cap=MAX_REVIEW):
    """Exact static review scope, not a claim that the scope has been read."""
    ranked, baseline = tuple(ranked), tuple(baseline)
    if (type(cap) is not int or not 1 <= cap <= 64
            or len(ranked) > 64 or len(set(ranked)) != len(ranked)
            or len(set(baseline)) != len(baseline)
            or not set(baseline) <= set(ranked) <= set(pool)):
        raise ValueError("invalid review window")
    keys = tuple(dict.fromkeys((*baseline, *ranked)))[:cap]
    for key in keys:
        if pool[key].source_id != key:
            raise ValueError("source identity mismatch")
    return tuple(k for k in keys if len(pool[k].text) <= 4096)


def prepare(query, pool, ranked, count, limit, plan):
    ranked = tuple(ranked)
    if (type(limit) is not int or limit <= 0 or len(ranked) > 64
            or len(set(ranked)) != len(ranked) or any(k not in pool for k in ranked)):
        raise ValueError("invalid frozen pool or budget")
    premises = shadow.bound_plan(query["question"], query["question_date"], plan)
    if joint._checked_count(count, qa.prompt(qa.ANSWER, query, ())) > limit:
        raise ValueError("question template over budget")
    baseline = qa.pack(query, pool, ranked, lambda p: joint._checked_count(count, p), limit)
    baseline_prompt = qa.prompt(qa.ANSWER, query, [pool[k] for k in baseline])
    baseline_tokens = joint._checked_count(count, baseline_prompt)
    if baseline_tokens > limit:
        raise ValueError("baseline budget drift")
    # The entire baseline plus a bounded number of challengers is reviewed.
    # An unreviewed challenger can never be selected by this experiment.
    sources = []
    for key in review_window(pool, ranked, baseline):
        row = pool[key]
        source = dict(id=key, date=row.occurred_at, text=row.text)
        sources.append(dict(source, revision=shadow.fingerprint(source)))
    return dict(schema="v8-protected-exchange/1", question=query["question"],
                date=query["question_date"], premises=premises,
                plan_sha256=plan["plan_sha256"], baseline=list(baseline),
                baseline_prompt_sha256=sha256(baseline_prompt.encode()).hexdigest(),
                baseline_tokens=baseline_tokens,
                ranked=list(ranked), limit=limit, sources=sources, cited=[])


def exchange(query, pool, ranked, count, limit, plan, request, report, *,
             reviewed_ids=None, max_drop=1):
    """Return a proposed packet, not an authorized answer.

    Rebuild the exact request from the current frozen input before accepting
    the review. The host owns the review's authenticity, cost and timing.
    max_drop=2 is an opt-in bounded pair exchange after single-drop stalls.
    Both modes share the same trial cap and exact full-prompt budget.
    """
    if type(max_drop) is not int or max_drop not in (1, 2):
        raise ValueError("unsupported exchange drop width")
    ranked = tuple(ranked)
    if request != prepare(query, pool, ranked, count, limit, plan):
        raise ValueError("exchange request drift")
    # A model may only review a strictly bounded subset. Bind its report to
    # precisely that subset; all other original sources remain protected.
    available = [s["id"] for s in request["sources"]]
    if reviewed_ids is None:
        reviewed_ids = tuple(available)
    else:
        reviewed_ids = tuple(reviewed_ids)
        if (not reviewed_ids or len(set(reviewed_ids)) != len(reviewed_ids)
                or [k for k in available if k in reviewed_ids] != list(reviewed_ids)):
            raise ValueError("invalid review subset")
    scoped = dict(request, sources=[s for s in request["sources"]
                                   if s["id"] in reviewed_ids])
    reviewed = shadow.validate_relations(scoped, report)
    relations = [r["relations"] for r in reviewed["premises"]]
    known = set(reviewed_ids)
    baseline = tuple(request["baseline"])
    rank = {key: i for i, key in enumerate(ranked)}
    irrelevant = set.intersection(*(set(r["irrelevant"]) for r in relations))
    # A source may have multiple spans with different relations. Irrelevance
    # never overrides even one support, counter or uncertain span.
    relevant = {k for r in relations for kind in ("support", "counter", "uncertain")
                for k in r[kind]}
    removable = (set(baseline) & irrelevant) - relevant - set(baseline[:1])
    protected = set(baseline) - removable
    counter = {k for r in relations for k in r["counter"]}
    cache = {}

    def cost(keys):
        if keys not in cache:
            cache[keys] = joint._checked_count(count, qa.prompt(
                qa.ANSWER, query, [pool[k] for k in keys]))
        return cache[keys]

    def score(keys):
        s = set(keys)
        # Counter coverage first; never count a reviewed conflict or uncertain
        # premise as supported, even if its adverse source is not in the packet.
        return (len(s & counter),
                sum(bool(s.intersection(r["support"])) and not r["counter"]
                    and not r["uncertain"] for r in relations),
                sum(bool(s.intersection(r["support"])) for r in relations))

    chosen, trials = baseline, 0
    if cost(()) <= limit:
        if cost(chosen) > limit:
            raise ValueError("baseline budget drift")
        while trials < MAX_TRIALS:
            best, best_score = chosen, score(chosen)
            # Preserve the old greedy path. Only spend remaining trials on
            # pair exchanges when no single-drop move improves the packet.
            droppable = tuple(x for x in chosen if x in removable)
            for width in range(1, max_drop + 1):
                for k in ranked:
                    if k not in known or k in chosen or k not in relevant:
                        continue
                    # A new supporting item cannot hide an already reviewed
                    # counter for the same premise. Try them as one group.
                    added = {k}
                    for r in relations:
                        if k in r["support"]:
                            added.update(r["counter"])
                    drops = ((), *((x,) for x in droppable)) if width == 1 else combinations(droppable, 2)
                    for drop in drops:
                        if trials >= MAX_TRIALS:
                            break
                        keys = (set(chosen) | added) - set(drop)
                        if len(keys) > 24 or not protected <= keys:
                            continue
                        candidate = tuple(sorted(keys, key=rank.__getitem__))
                        value = score(candidate)
                        if value <= score(chosen):
                            continue
                        trials += 1
                        if cost(candidate) <= limit and (
                                value > best_score or (value == best_score
                                and (cost(candidate), tuple(rank[x] for x in candidate))
                                < (cost(best), tuple(rank[x] for x in best)))):
                            best, best_score = candidate, value
                    if trials >= MAX_TRIALS:
                        break
                if best != chosen or trials >= MAX_TRIALS:
                    break
            if best == chosen:
                break
            chosen = best
    return dict(control=baseline, packet=chosen, control_tokens=cost(baseline),
                packet_tokens=cost(chosen), trials=trials,
                protected=sorted(protected), removed=sorted(set(baseline)-set(chosen)),
                unpacked_counter=sorted(counter-set(chosen)),
                reviewed_sources=len(known), unreviewed_sources=len(set(ranked)-known),
                unresolved=[r["id"] for r in reviewed["premises"]
                            if r["state"] != "supported"
                            or not set(r["relations"]["support"]) & set(chosen)],
                formal_gate=False, entailment_verified=False, delivery_authorized=False)


def orders(query, record, count, limit, plan):
    """Use the same blind public projection and original BM25 Top-64."""
    if query["case_id"] != record["case_id"]:
        raise ValueError("case mismatch")
    pool = qa.projection(record, query["question_date"])
    ranked = tuple(qa.bm25(query["question"], [pool[k] for k in sorted(pool)], 64))
    return pool, ranked, prepare(query, pool, ranked, count, limit, plan)
