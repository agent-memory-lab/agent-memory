"""Development-only whole-turn budget oracle for the fixed MiniLM candidate pool.

Freeze every subset's actual rendered token count before reading gold labels.
An optimistic whole-turn oracle ignores additional unlabelled dependencies; it
cannot prove semantic sufficiency or impossibility of a shorter valid excerpt.
No Reader dispatch, weights, or change to runtime policy.
"""
import argparse
import asyncio
from collections import Counter
import json
from pathlib import Path
import tempfile

from agent_memory import AgentMemory, MemoryScope
from agent_memory.retrieval.evidence import MAX_SOURCE_WINDOW_CHARS, SourceEvidence
from agent_memory.retrieval.minimum_evidence import minimum_evidence
from agent_memory.retrieval.premise_discovery import ranked_evidence
from examples.v8_span_selector import REVISION
from . import development_retrieval as dev
from .public_retrieval import DATASET_SHA256, make_split, sha, stable
from .v8_mandatory_plan_audit import SCHEMA as BLIND_SCHEMA
from .v8_reader_delivery import CANDIDATE_LIMITS, DEPTH, labels, ranked, seed

SCHEMA = "v8-whole-turn-budget-oracle/1"
BUDGET = 256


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
                branch=diagnostic["branch"])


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
    for row in trace["rows"]:
        r = truth[row["case_id"]]
        gold = {} if "_abs" in r["question_id"] else labels(r)
        result = classify(row, gold)
        totals[result["category"]] += 1
        cases.append(dict(case_id=row["case_id"], question_type=r["question_type"],
                          **result))
    dev.write_new(output, dict(schema=SCHEMA, trace_sha256=expected_sha, budget=BUDGET,
                               totals=dict(totals), cases=cases,
                               answer_accuracy=None, semantic_sufficiency=None))
    print(json.dumps(totals, sort_keys=True))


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
