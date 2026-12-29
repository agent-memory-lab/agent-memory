"""Experimental, label-blind gap projection; no semantic or delivery authority.

This is a shadow of the existing protected review, not a new Reader call.
An observed support relation remains a hypothesis, never a proven premise.
"""


def project_relations(relations, ranked, reviewed_ids, packet, *, reviewable_ids=None):
    """Project a validated relation report onto the actual selected packet.

    Search means the reviewed candidate pool lacks a support hypothesis, not
    global absence. Repack is a proposal, not proof of budget feasibility.
    """
    ranked, reviewed_ids, packet = map(tuple, (ranked, reviewed_ids, packet))
    pool, reviewed, sent = map(set, (ranked, reviewed_ids, packet))
    if (len(pool) != len(ranked) or len(reviewed) != len(reviewed_ids)
            or len(sent) != len(packet) or not reviewed <= pool or not sent <= pool):
        raise ValueError("invalid projection scope")
    # A frozen review contract can cover fewer sources than the rank pool.
    # An exhausted contract must not propose another impossible in-scope batch.
    frontier = pool
    if reviewable_ids is not None:
        reviewable_ids = tuple(reviewable_ids)
        frontier = set(reviewable_ids)
        if len(frontier) != len(reviewable_ids) or not reviewed <= frontier <= pool:
            raise ValueError("invalid review frontier")
    if not reviewed or not relations:
        raise ValueError("empty relation review")
    rows = []
    seen = set()
    for premise in relations:
        pid = premise["id"]
        if pid in seen:
            raise ValueError("duplicate premise")
        seen.add(pid)
        g = premise["relations"]
        if set(g) != {"support", "counter", "uncertain", "irrelevant"}:
            raise ValueError("invalid relation groups")
        support, counter, uncertain, irrelevant = (set(g[k]) for k in
            ("support", "counter", "uncertain", "irrelevant"))
        if support | counter | uncertain | irrelevant != reviewed:
            raise ValueError("incomplete review scope")
        if counter:
            state, action = "counter_hypothesis", "resolve_conflict"
        elif uncertain:
            state, action = "unverified", "verify"
        elif support & sent:
            state, action = "packed_support_hypothesis", "verify"
        elif support:
            state, action = "unpacked_support_hypothesis", "repack"
        elif reviewed != frontier:
            state, action = "candidate_unreviewed", "review_more"
        elif frontier != pool:
            state, action = "review_scope_exhausted", "replan_review_scope"
        else:
            state, action = "no_support_in_reviewed_pool", "search"
        rows.append(dict(id=pid, state=state, action=action,
                         packed_support=sorted(support & sent),
                         unpacked_support=sorted(support - sent),
                         counter=sorted(counter), uncertain=sorted(uncertain)))
    result = dict(premises=rows, unreviewed_candidates=len(pool - reviewed),
                  budget_status="not_evaluated", entailment_verified=False,
                  delivery_authorized=False, may_stop=False)
    if reviewable_ids is not None:
        result.update(reviewable_remaining=len(frontier - reviewed),
                      outside_review_scope=len(pool - frontier))
    return result


def project_decision(decision, ranked, *, reviewable_ids=None):
    """Use the real protected-review result, preserving its frozen control.

    The report is revalidated against the exact scoped request; invalid/no
    plan/over-budget statuses are execution failures, not missing facts.
    """
    ranked = tuple(ranked)
    status = decision["review_status"]
    if status != "valid":
        if status not in ("invalid", "no_plan", "over_budget_or_scope", "answer_over_budget"):
            raise ValueError("unknown review status")
        return dict(premises=[], unreviewed_candidates=len(ranked),
                    execution_status=status, budget_status="not_evaluated",
                    entailment_verified=False, delivery_authorized=False, may_stop=False)
    from . import v8_premise_shadow as shadow
    req = decision["review"]
    if (tuple(req["ranked"]) != ranked or tuple(req["baseline"]) != tuple(decision["control"])):
        raise ValueError("review scope drift")
    ids = tuple(s["id"] for s in req["sources"])
    result = shadow.validate_relations(req, decision["report"])
    projected = project_relations(result["premises"], ranked, ids, decision["packet"],
                                  reviewable_ids=reviewable_ids)
    if (decision["classified_sources"] != len(ids)
            or decision["unreviewed_sources"] != projected["unreviewed_candidates"]):
        raise ValueError("review receipt drift")
    return dict(projected, execution_status=status)


def propose_with_gaps(query, pool, ranked, count, plan, predict, physical):
    """Opt-in experimental path; reuse the original call and actual receipt."""
    from . import v8_protected_review as review
    ranked = tuple(ranked)
    decision = review.propose(query, pool, ranked, count, plan, predict, physical)
    frontier = None
    if decision["review_status"] == "valid":
        from . import v8_protected_exchange as exchange
        request = exchange.prepare(query, pool, ranked, count, review.ANSWER_LIMIT, plan)
        frontier = tuple(s["id"] for s in request["sources"])
    return decision, project_decision(decision, ranked, reviewable_ids=frontier)


def merge_review_reports(request, batches):
    """Merge disjoint reviewed subsets of one frozen exchange request.

    Revalidate each source-bound report before joining. An overlapping batch
    is not progress and must not silently overwrite a prior relation. No
    semantic authority, usage receipt or completeness proof is created.
    """
    from . import v8_premise_shadow as shadow
    from . import v8_protected_exchange as exchange

    sources = request["sources"]
    available = tuple(s["id"] for s in sources)
    if (not available or len(available) > exchange.MAX_REVIEW
            or len(set(available)) != len(available)
            or type(batches) not in (tuple, list)
            or not 1 <= len(batches) <= len(available)):
        raise ValueError("invalid review batch scope")
    seen = set()
    rows = {p["id"]: [] for p in request["premises"]}
    order = {k: i for i, k in enumerate(available)}
    for scoped, report in batches:
        ids = tuple(s["id"] for s in scoped["sources"])
        selected = set(ids)
        if (not ids or len(selected) != len(ids) or seen & selected
                or tuple(k for k in available if k in selected) != ids
                or scoped != dict(request, sources=[s for s in sources
                                                   if s["id"] in selected])):
            raise ValueError("overlapping or drifting review batch")
        shadow.validate_relations(scoped, report)
        for row in report["premises"]:
            rows[row["id"]].extend(dict(span) for span in row["relations"])
        seen.update(selected)
    combined = dict(request, sources=[s for s in sources if s["id"] in seen])
    merged = dict(request_sha256=shadow.fingerprint(combined), premises=[
        dict(id=p["id"], relations=sorted(rows[p["id"]],
             key=lambda s: (order[s["source"]], s["start"], s["end"])))
        for p in request["premises"]])
    # The original validator's span cap is still binding across the union.
    shadow.validate_relations(combined, merged)
    return combined, merged


def repack_reviewed(query, pool, ranked, count, limit, plan, request, batches, *,
                    max_drop=1):
    """Opt-in replay of accumulated review into the existing exact-budget exchange.

    No model invocation. Caller owns the already-spent review allowances and
    may not treat this proposal as a verified answer or authorization.
    """
    from . import v8_protected_exchange as exchange

    ranked = tuple(ranked)
    if request != exchange.prepare(query, pool, ranked, count, limit, plan):
        raise ValueError("exchange request drift")
    scoped, report = merge_review_reports(request, batches)
    ids = tuple(s["id"] for s in scoped["sources"])
    result = exchange.exchange(query, pool, ranked, count, limit, plan,
                               request, report, reviewed_ids=ids, max_drop=max_drop)
    decision = dict(result, review_status="valid", review=scoped,
                    report=report, classified_sources=len(ids))
    projection = project_decision(
        decision, ranked, reviewable_ids=tuple(s["id"] for s in request["sources"]))
    return dict(exchange=result, projection=projection,
                review_batch_count=len(batches), new_model_calls=0,
                prior_review_usage_unaccounted=True, formal_gate=False,
                delivery_authorized=False, entailment_verified=False)
