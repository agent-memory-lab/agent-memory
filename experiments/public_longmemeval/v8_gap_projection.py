"""Experimental, label-blind gap projection; no semantic or delivery authority.

This is a shadow of the existing protected review, not a new Reader call.
An observed support relation remains a hypothesis, never a proven premise.
"""


def project_relations(relations, ranked, reviewed_ids, packet):
    """Project a validated relation report onto the actual selected packet.

    Search means the reviewed candidate pool lacks a support hypothesis, not
    global absence. Repack is a proposal, not proof of budget feasibility.
    """
    ranked, reviewed_ids, packet = map(tuple, (ranked, reviewed_ids, packet))
    pool, reviewed, sent = map(set, (ranked, reviewed_ids, packet))
    if (len(pool) != len(ranked) or len(reviewed) != len(reviewed_ids)
            or len(sent) != len(packet) or not reviewed <= pool or not sent <= pool):
        raise ValueError("invalid projection scope")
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
        elif reviewed != pool:
            state, action = "candidate_unreviewed", "review_more"
        else:
            state, action = "no_support_in_reviewed_pool", "search"
        rows.append(dict(id=pid, state=state, action=action,
                         packed_support=sorted(support & sent),
                         unpacked_support=sorted(support - sent),
                         counter=sorted(counter), uncertain=sorted(uncertain)))
    return dict(premises=rows, unreviewed_candidates=len(pool - reviewed),
                budget_status="not_evaluated", entailment_verified=False,
                delivery_authorized=False, may_stop=False)


def project_decision(decision, ranked):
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
    projected = project_relations(result["premises"], ranked, ids, decision["packet"])
    if (decision["classified_sources"] != len(ids)
            or decision["unreviewed_sources"] != projected["unreviewed_candidates"]):
        raise ValueError("review receipt drift")
    return dict(projected, execution_status=status)


def propose_with_gaps(query, pool, ranked, count, plan, predict, physical):
    """Opt-in experimental path; reuse the original call and actual receipt."""
    from . import v8_protected_review as review
    ranked = tuple(ranked)
    decision = review.propose(query, pool, ranked, count, plan, predict, physical)
    return decision, project_decision(decision, ranked)
