"""Synthetic V8 counterexample for host-reviewed dates, outside benchmark scoring.

The host has already applied scope, valid/known time, and supersession. It
independently binds every relevant date in the eligible candidate snapshot.
This experiment cannot infer those bindings or authorize a delivery.
"""
from collections import Counter
from hashlib import sha256
import itertools
import json

from agent_memory import MemoryScope
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_research_contracts import EvidenceRecord, digest
from agent_memory.retrieval.packing import token_estimate
from agent_memory.retrieval.temporal_join import (
    DateWitness, EventDateOperand, assess_day_join, compile_day_join,
)
from . import development_retrieval as dev
from .v8_selection import select


def reserve_day_evidence(plan, records, witnesses):
    """Check the complete host input before any excerpt can hide a conflict."""
    check = assess_day_join(plan, plan.contract, records, witnesses)
    if check.status != "resolved":
        return check.status, ()
    keys = set(check.resolution.evidence_keys)
    chosen = tuple(r for r in records if r.key in keys)
    query = plan.contract.query
    if len(chosen) > query.limit or sum(token_estimate(r.text) for r in chosen) > query.token_budget:
        return "budget", ()
    return "ready", chosen


def scenario(state, *, limit=10, token_budget=2048):
    """One transcript, equal-sized windows, three irrelevant lexical matches."""
    query = MemoryQuery(MemoryScope("orion", session_id="trial"), "Orion switch acceptance",
                        include_current_state=False, limit=limit, token_budget=token_budget)
    plan = compile_day_join(query, EventDateOperand("orion", "switch", "Orion switch"),
                            EventDateOperand("orion", "acceptance", "Orion acceptance"))
    left, right = (rid for rid, _ in plan.operands)
    original = ("Orion switch 2025-09-01", left, "2025-09-01")
    receipt = ("Orion acceptance 2025-09-03", right, "2025-09-03")
    revision = ("Revised switch 2025-08-15", left, "2025-08-15")
    events = {"before": [original, receipt], "after": [receipt, revision],
              "conflict": [original, receipt, revision]}[state]
    events.extend((f"Orion switch acceptance rehearsal {i}", None, None) for i in range(3))
    turns = [dict(role="user", content=(s + " ordinary project notes" * 90)[:1800]) for s, _, _ in events]
    sessions = [dict(source_id="session-0000", occurred_at="2025-12-01", turns=turns)]
    windows = dev.make_windows(dict(case_id="synthetic", sessions=sessions), window_mode="turn-aligned")
    records, witnesses = {}, {}
    for (wid, w), (_, rid, date) in zip(windows.items(), events, strict=True):
        text = w["text"]
        checksum = sha256(text.encode()).hexdigest()
        records[wid] = EvidenceRecord(digest((wid, checksum, "v1")), wid, text, checksum, "v1")
        if rid:
            witnesses[wid] = DateWitness.bind(plan, rid, records[wid], offset=text.index(date), day=date)
    return plan, sessions, windows, records, witnesses


def replay(state):
    plan, sessions, windows, records, witnesses = scenario(state)
    annotations = tuple(witnesses.values())
    baseline, protected = Counter(), Counter()
    for order in itertools.permutations(windows):
        pool = {k: [[0, len(windows[k]["text"])]] for k in order}
        spans = select(plan.contract.query.text, sessions, windows, pool, {})["turn"]
        if any(lo != 0 or hi != len(records[k].text) for k, lo, hi in spans):
            raise ValueError("cannot bind an excerpt as a complete window")
        ids = [k for k, _, _ in spans]
        subset = assess_day_join(plan, plan.contract, tuple(records[k] for k in ids),
                                 tuple(witnesses[k] for k in ids if k in witnesses))
        baseline[subset.status] += 1
        status, chosen = reserve_day_evidence(plan, tuple(records[k] for k in order), annotations)
        if status == "ready":
            # Recompute using only the reserved records. No omitted source can
            # contribute an operand to the result.
            status = assess_day_join(plan, plan.contract, chosen, annotations).status
        protected[status] += 1
    return dict(subset_first=dict(baseline), candidates_first=dict(protected))


if __name__ == "__main__":
    print(json.dumps({state: replay(state) for state in ("before", "after", "conflict")}, indent=2))
