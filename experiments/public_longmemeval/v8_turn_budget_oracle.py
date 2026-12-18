"""Development-only whole-turn budget oracle for the fixed MiniLM candidate pool.

Freeze every subset's actual rendered token count before reading gold labels.
An optimistic whole-turn oracle ignores additional unlabelled dependencies; it
cannot prove semantic sufficiency or impossibility of a shorter valid excerpt.
No Reader dispatch, weights, or change to runtime policy.
"""
import argparse
from dataclasses import replace
import asyncio
from collections import Counter
import json
from pathlib import Path
import tempfile

from agent_memory import AgentMemory, MemoryScope
from agent_memory.retrieval.analyzer import lexical_terms, query_content_anchors
from agent_memory.retrieval.coverage_plan import _term_key
from agent_memory.retrieval.evidence import MAX_SOURCE_WINDOW_CHARS, SourceEvidence, SourceSpan
from agent_memory.retrieval.minimum_evidence import minimum_evidence
from agent_memory.retrieval.premise_discovery import _context_interval, _update_interval, ranked_evidence
from examples.v8_span_selector import REVISION
from . import development_retrieval as dev
from .public_retrieval import DATASET_SHA256, make_split, sha, stable
from .v8_mandatory_plan_audit import SCHEMA as BLIND_SCHEMA
from .v8_reader_delivery import CANDIDATE_LIMITS, DEPTH, labels, ranked, seed

SCHEMA = "v8-whole-turn-budget-oracle/3"
BUDGET = 256


def mandatory_joint(question, bundle, count, baseline, diagnostic):
    """Research-only: same primary and detected update intervals, joint optional turns.

    Enumerate all whole-turn additions or expansions. Neither the primary nor
    any detected amendment may be removed or shortened. Change the baseline
    only for strictly greater distinct lexical anchor coverage. This is not
    semantic entailment and is never used for Reader dispatch.
    """
    if diagnostic["branch"] != "mandatory_update":
        return None
    rows = bundle.relevant_memories
    terms = {_term_key(t) for t in query_content_anchors(question)}
    updates = {m.id: ref for m in rows if (ref := _update_interval(m, terms))}
    primary = next((m for m in rows if m.id in diagnostic["initial_ids"]), rows[0])
    anchor = _context_interval(primary, terms)
    if primary.id in updates:
        linked = updates[primary.id].span
        anchor = replace(anchor, span=SourceSpan(min(anchor.span.start, linked.start),
                                                 max(anchor.span.end, linked.end)))
    reserved = {**updates, primary.id: anchor}
    if set(reserved) != set(diagnostic["mandatory_ids"]):
        raise ValueError("mandatory source drift")
    whole = [SourceEvidence.from_quote(m.id, m.text) for m in rows]

    def coords(packet):
        return [[r.source_id, r.span.start, r.span.end] for r in packet.citations]

    def utility(packet):
        if not packet.prompt:
            return 0
        words = set().union(*(set(map(_term_key, lexical_terms(e["text"])))
                              for e in json.loads(packet.prompt)["evidence"]))
        return len(terms & words)

    values, winner, best = [], baseline, None
    original_utility = utility(baseline)
    for mask in range(1 << len(rows)):
        refs = {**reserved, **{r.source_id: r for i, r in enumerate(whole) if mask & (1 << i)}}
        packet = minimum_evidence(bundle, question, ((tuple(refs.values()),),),
                                  count_input=count, input_budget=2**31-1, item_limit=DEPTH)
        if packet.status != "covered" or set(packet.citations) != set(refs.values()):
            raise ValueError("constrained subset mismatch")
        value = utility(packet)
        values.append(packet.input_tokens)
        # Rank only among strict gains; no substitution on lexical ties.
        score = (-value, packet.input_tokens, mask)
        if (packet.input_tokens <= BUDGET and value > original_utility
                and (best is None or score < best)):
            winner, best = packet, score
    # Counterfactual only: remove exactly one required source entirely.
    # Never dispatch a resulting packet. Cost includes all remaining detected
    # dependencies. None marks an empty or forbidden subset, not zero cost.
    omissions = []
    for omitted in reserved:
        costs = []
        for mask in range(1 << len(rows)):
            chosen = {r.source_id: r for i, r in enumerate(whole) if mask & (1 << i)}
            refs = {**{k: r for k, r in reserved.items() if k != omitted}, **chosen}
            if omitted in chosen or not refs:
                costs.append(None)
                continue
            packet = minimum_evidence(bundle, question, ((tuple(refs.values()),),),
                                      count_input=count, input_budget=2**31-1, item_limit=DEPTH)
            if packet.status != "covered" or set(packet.citations) != set(refs.values()):
                raise ValueError("omission counterfactual source mismatch")
            costs.append(packet.input_tokens)
        omissions.append(dict(source=omitted,
                              kind=("primary_update" if omitted in updates else "primary")
                              if omitted == primary.id else "update",
                              costs=costs))
    return dict(omissions=omissions, primary=primary.id, required=[[r.source_id, r.span.start, r.span.end]
                                             for r in reserved.values()],
                costs=values, selected=coords(winner), input=winner.input_tokens or 0,
                base_anchors=original_utility, selected_anchors=utility(winner),
                selected_mask=best[2] if best is not None else None)


def score_mandatory_joint(row, gold):
    """Post-freeze: measure constrained feasibility and blind policy changes."""
    joint = row["mandatory_joint"]
    if joint is None:
        return None
    pool = dict(row["pool"])
    keys = list(pool)
    required = {k: (a, b) for k, a, b in joint["required"]}
    if (len(required) != len(joint["required"]) or joint["primary"] not in required
            or any(k not in pool or not 0 <= a < b <= pool[k] for k, (a, b) in required.items())
            or len(joint["costs"]) != 1 << len(keys)
            or any(type(v) is not int or v <= 0 for v in joint["costs"])
            or not 0 <= joint["input"] <= BUDGET
            or bool(joint["selected"]) != bool(joint["input"])
            or any(k not in pool or not 0 <= a < b <= pool[k] for k, a, b in joint["selected"])):
        raise ValueError("invalid constrained trace")
    def covers(spans, targets):
        return {k for k, (a, b) in targets.items()
                if any(s == k and i <= a and j >= b for s, i, j in spans)}
    mask = joint["selected_mask"]
    if mask is None:
        if joint["selected"] != row["selected"] or joint["input"] != row["input"] or joint["selected_anchors"] != joint["base_anchors"]:
            raise ValueError("unchanged policy drift")
    else:
        expected = {**required, **{k: (0, pool[k]) for i, k in enumerate(keys) if mask & (1 << i)}}
        if (type(mask) is not int or not 0 <= mask < len(joint["costs"])
                or joint["input"] != joint["costs"][mask]
                or joint["selected_anchors"] <= joint["base_anchors"]
                or {k: (a, b) for k, a, b in joint["selected"]} != expected
                or len(joint["selected"]) != len(expected)):
            raise ValueError("invalid selected constrained plan")
    if joint["selected"] and covers(joint["selected"], required) != set(required):
        raise ValueError("required interval missing")
    old = covers(row["selected"], gold)
    new = covers(joint["selected"], gold)
    fixed = covers(joint["required"], gold)
    need = set(gold) - fixed
    need_mask = sum(1 << i for i, k in enumerate(keys) if k in need)
    feasible = bool(gold and set(gold) <= set(pool) and any(
        cost <= BUDGET and mask & need_mask == need_mask
        for mask, cost in enumerate(joint["costs"])))
    return dict(constrained_feasible=feasible, changed=joint["selected_mask"] is not None,
                gained_turns=len(new - old), lost_turns=len(old - new),
                gained_complete=bool(gold and new == set(gold) and old != set(gold)),
                lost_complete=bool(gold and old == set(gold) and new != set(gold)),
                selected_full_turns=len(new), input_delta=joint["input"] - row["input"])


def omission_feasibility(row, gold):
    """Scorer-only diagnosis; feasibility after dropping a source is NOT safety."""
    joint = row["mandatory_joint"]
    pool = dict(row["pool"])
    keys = list(pool)
    required = {k: (a, b) for k, a, b in joint["required"]}
    seen = set()
    feasible = set()
    for entry in joint["omissions"]:
        omitted, kind, costs = entry["source"], entry["kind"], entry["costs"]
        if (omitted not in required or omitted in seen
                or kind not in ("primary", "primary_update", "update")
                or (omitted == joint["primary"]) != (kind != "update")
                or len(costs) != 1 << len(keys)):
            raise ValueError("invalid omission identity")
        seen.add(omitted)
        remaining = {k: v for k, v in required.items() if k != omitted}
        forbidden = 1 << keys.index(omitted)
        fixed = {k for k, (a, b) in gold.items()
                 if k in remaining and remaining[k][0] <= a and remaining[k][1] >= b}
        needed = sum(1 << i for i, k in enumerate(keys) if k in gold and k not in fixed)
        possible = False
        for mask, cost in enumerate(costs):
            absent = bool(mask & forbidden) or (not remaining and mask == 0)
            if absent:
                if cost is not None:
                    raise ValueError("omitted source or empty subset counted")
                continue
            if type(cost) is not int or cost <= 0:
                raise ValueError("invalid omission token cost")
            if cost <= BUDGET and mask & needed == needed:
                possible = True
        if gold and omitted not in gold and set(gold) <= set(pool) and possible:
            feasible.add(kind)
    if seen != set(required):
        raise ValueError("incomplete omission trace")
    return dict(any=bool(feasible), primary="primary" in feasible,
                primary_update="primary_update" in feasible, update="update" in feasible)


def costs(question, bundle, count):
    """Enumerate all nonempty subsets; do not assume monotone tokenizer cost."""
    rows = bundle.relevant_memories
    if len(rows) > DEPTH or len({m.id for m in rows}) != len(rows):
        raise ValueError("unexpected candidate pool")
    refs = [SourceEvidence.from_quote(m.id, m.text) for m in rows]
    values = []
    for mask in range(1, 1 << len(rows)):
        selected = tuple(ref for i, ref in enumerate(refs) if mask & (1 << i))
        packet = minimum_evidence(bundle, question, ((selected,),), count_input=count,
                                  input_budget=2**31-1, item_limit=DEPTH)
        if packet.status != "covered" or set(packet.citations) != set(selected):
            raise ValueError("whole-turn oracle source mismatch")
        values.append(packet.input_tokens)
    diagnostic = {}
    packet = ranked_evidence(question, bundle, count_input=count, input_budget=BUDGET,
                             item_limit=DEPTH, diagnostics=diagnostic)
    return dict(pool=[[m.id, len(m.text)] for m in rows], costs=values,
                selected=[[r.source_id, r.span.start, r.span.end] for r in packet.citations],
                input=packet.input_tokens or 0, status=packet.status,
                branch=diagnostic["branch"],
                mandatory_joint=mandatory_joint(question, bundle, count, packet, diagnostic))


def classify(row, gold):
    pool = dict(row["pool"])
    n = len(pool)
    if (n != len(row["pool"]) or n > DEPTH or len(row["costs"]) != (1 << n) - 1
            or any(type(v) is not int or v <= 0 for v in row["costs"])
            or not 0 <= row["input"] <= BUDGET
            or bool(row["selected"]) != bool(row["input"])
            or any(k not in pool or not 0 <= a < b <= pool[k]
                   for k, a, b in row["selected"])):
        raise ValueError("invalid frozen subset trace")
    if not gold:
        return {"category": "unscored", "gold_turns": 0}
    available = set(pool) & set(gold)
    for k in available:
        if not 0 <= gold[k][0] < gold[k][1] <= pool[k]:
            raise ValueError("gold occurrence coordinate mismatch")
    full = {k for k, (a, b) in gold.items()
            if any(s == k and i <= a and j >= b for s, i, j in row["selected"])}
    mask = sum(1 << i for i, k in enumerate(pool) if k in gold)
    min_tokens = None
    max_turns = 0
    for i, value in enumerate(row["costs"], 1):
        hits = (i & mask).bit_count()
        if value <= BUDGET:
            max_turns = max(max_turns, hits)
        if len(available) == len(gold) and i & mask == mask:
            min_tokens = value if min_tokens is None else min(value, min_tokens)
    if len(full) == len(gold):
        category = "selected_complete"
    elif len(available) != len(gold):
        category = "candidate_missing"
    elif min_tokens is not None and min_tokens <= BUDGET:
        category = "whole_turn_feasible_not_selected"
    else:
        category = "whole_turn_infeasible"
    return dict(category=category, gold_turns=len(gold), available_turns=len(available),
                selected_full_turns=len(full), oracle_max_full_turns=max_turns,
                all_gold_whole_turn_min_tokens=min_tokens)


async def freeze(blind, expected_sha, tokenizer_dir, output):
    from transformers import AutoTokenizer
    if sha(blind) != expected_sha or (tokenizer_dir / "revision").read_text().strip() != REVISION:
        raise ValueError("unexpected frozen inputs")
    data = json.loads(blind.read_text(encoding="utf-8"))
    if data["schema"] != BLIND_SCHEMA or data["dataset"] != DATASET_SHA256:
        raise ValueError("unexpected blind schema")
    keys = [r["query"]["case_id"] for r in data["rows"]]
    if len(keys) != 50 or keys != sorted(set(keys)):
        raise ValueError("unexpected development cohort")
    tokenizer = AutoTokenizer.from_pretrained(tokenizer_dir, local_files_only=True, use_fast=True)

    def count(packet):
        p = json.loads(packet)
        return len(tokenizer(p["question"], "\n\n".join(e["text"] for e in p["evidence"]),
                             truncation=False).input_ids)

    results = []
    with tempfile.TemporaryDirectory() as root:
        for row in data["rows"]:
            query, record = row["query"], row["corpus"]
            key, question = query["case_id"], query["question"]
            if set(query) != {"case_id", "question", "question_date"} or key != record["case_id"]:
                raise ValueError("unexpected query")
            candidates = ranked(question, record)
            scope = MemoryScope("development", session_id=key)
            db = Path(root) / (key + ".db")
            pipeline = await seed(db, scope, question, candidates)
            async with AgentMemory.local(db, scope=scope, recall_pipeline=pipeline,
                                         limits=CANDIDATE_LIMITS) as memory:
                bundle = await memory.recall(question)
                if {m.id: m.text for m in bundle.relevant_memories} != {
                    r.source_id: r.text for r in candidates if len(r.text) <= MAX_SOURCE_WINDOW_CHARS
                }:
                    raise ValueError("candidate pool drift")
                results.append(dict(case_id=key, **costs(question, bundle, count)))
    dev.write_new(output, dict(schema=SCHEMA, dataset=DATASET_SHA256, tokenizer=REVISION,
                               blind_sha256=expected_sha, budget=BUDGET,
                               model_calls=0, rows=results))


def score(frozen, expected_sha, data, output):
    if sha(frozen) != expected_sha or sha(data) != DATASET_SHA256:
        raise ValueError("frozen trace or dataset mismatch")
    trace = json.loads(frozen.read_text(encoding="utf-8"))
    if (trace["schema"] != SCHEMA or trace["dataset"] != DATASET_SHA256
            or trace["tokenizer"] != REVISION or trace["budget"] != BUDGET
            or trace["model_calls"] != 0):
        raise ValueError("unexpected trace identity")
    raw = json.loads(data.read_text(encoding="utf-8"))
    selected = set(make_split(raw)["development"])
    truth = {"case-" + stable(r["question_id"])[:24]: r for r in raw
             if r["question_id"] in selected}
    if len(truth) != 50 or [r["case_id"] for r in trace["rows"]] != sorted(truth):
        raise ValueError("unexpected score cohort")
    totals = Counter()
    cases = []
    joint_totals = Counter()
    omission_totals = Counter()
    for row in trace["rows"]:
        r = truth[row["case_id"]]
        gold = {} if "_abs" in r["question_id"] else labels(r)
        result = classify(row, gold)
        totals[result["category"]] += 1
        joint = score_mandatory_joint(row, gold)
        omission = None
        if joint is not None:
            joint_totals.update(cases=1, **joint)
            omission = omission_feasibility(row, gold)
            if result["category"] == "whole_turn_feasible_not_selected" and not joint["constrained_feasible"]:
                omission_totals.update(cases=1, **omission)
            if result["category"] == "whole_turn_feasible_not_selected":
                joint_totals.update(optimistic_misses=1,
                                    constrained_feasible_misses=int(joint["constrained_feasible"]))
        cases.append(dict(case_id=row["case_id"], question_type=r["question_type"],
                          mandatory_joint=joint, omission_feasibility=omission, **result))
    dev.write_new(output, dict(schema=SCHEMA, trace_sha256=expected_sha, budget=BUDGET,
                               totals=dict(totals), mandatory_joint=dict(joint_totals),
                               omission_feasibility=dict(omission_totals), cases=cases,
                               answer_accuracy=None, semantic_sufficiency=None))
    print(json.dumps(dict(totals=totals, mandatory_joint=joint_totals,
                          omission_feasibility=omission_totals), sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("freeze", "score"))
    for name in ("blind", "tokenizer", "frozen", "data", "output"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--digest", required=True)
    args = parser.parse_args()
    if args.stage == "freeze":
        asyncio.run(freeze(args.blind, args.digest, args.tokenizer, args.output))
    else:
        score(args.frozen, args.digest, args.data, args.output)
