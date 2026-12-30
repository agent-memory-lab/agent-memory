"""R12-R10g: strong original-text retrieval control at four input budgets.

Question-only explicit endpoints are retrieval hints, not semantic premises.
Same visible turns and full native tokenizer; no generation or label in selection.
"""
import argparse
from fractions import Fraction
import json
from pathlib import Path

from agent_memory.retrieval.coverage_plan import explicit_endpoints
from . import v8_active_qa as qa
from . import v8_active_score as original
from . import v8_fixed_reader_preflight as fixed
from . import v8_reader_oracle_preflight as oracle
from . import v8_reader_oracle_qa as private
from . import v8_shared_shard as shards

BUDGETS = (256, 512, 1024, 2048)
DEPTH = 64
PINS = dict(schema="v8-endpoint-rag-preflight/1", budgets=list(BUDGETS),
            depth=DEPTH, rrf_k=60, receipt_sha256=fixed.RECEIPT_SHA256,
            dataset=qa.DATASET_SHA256, revision=qa.REVISION,
            weight_sha=qa.WEIGHTS, template_sha=qa.TEMPLATE,
            generation_calls=0, formal_gate=False, delivery_authorized=False)


def rank(question, pool):
    rows = [pool[k] for k in sorted(pool)]
    baseline = tuple(qa.bm25(question, rows, DEPTH))
    endpoints = explicit_endpoints(question)
    if not endpoints:
        return baseline, baseline, 0
    score = {}
    for ordering in (baseline, *(qa.bm25(q, rows, DEPTH) for q in endpoints)):
        for i, key in enumerate(ordering, 1):
            score[key] = score.get(key, Fraction()) + Fraction(1, 60 + i)
    original_rank = {k: i for i, k in enumerate(baseline)}
    fused = tuple(sorted(score, key=lambda k: (-score[k], original_rank.get(k, DEPTH), k))[:DEPTH])
    return baseline, fused, len(endpoints)


def freeze_case(query, record, count, expected):
    restored = fixed.restore_case(query, record, count, expected)
    pool = qa.projection(record, query["question_date"])
    base, fused, n = rank(query["question"], pool)
    packets = {}
    for name, ranked in (("bm25", base), ("endpoint_rrf", fused)):
        arms = {}
        for limit in BUDGETS:
            keys = qa.pack(query, pool, ranked, count, limit)
            rendered = qa.prompt(qa.ANSWER, query, [pool[k] for k in keys])
            tokens = count(rendered)
            fixed.require(type(tokens) is int and tokens > 0 and
                          (tokens <= limit or not keys))
            arms[str(limit)] = dict(keys=list(keys), tokens=tokens,
                                    sha256=fixed.digest(rendered),
                                    over_budget=tokens > limit)
        packets[name] = dict(ranked=list(ranked), budgets=arms)
    fixed.require(packets["bm25"]["budgets"]["512"]["sha256"] == restored["original_prompt_sha256"])
    return dict(case_id=query["case_id"], endpoint_count=n, arms=packets)


def audit(row, required):
    ids = set(required or ())
    arms = {}
    for name, arm in row["arms"].items():
        arms[name] = dict(candidate_hits=len(ids & set(arm["ranked"])), budgets={})
        for budget, packet in arm["budgets"].items():
            hit = ids & set(packet["keys"])
            arms[name]["budgets"][budget] = dict(hits=len(hit), whole=bool(ids) and hit == ids,
                                                tokens=packet["tokens"], over_budget=packet["over_budget"])
    return dict(case_id=row["case_id"], endpoint_count=row["endpoint_count"],
                refusal=required is None, required=len(ids), arms=arms)


def summarize(rows):
    fixed.require(len(rows) == len({r["case_id"] for r in rows}) == 50 and
                  sum(r["refusal"] for r in rows) == 6 and sum(r["required"] for r in rows) == 79)
    answerable = [r for r in rows if not r["refusal"]]
    result = dict(PINS, n=50, answerable=44, required=79, qa_accuracy=None,
                  endpoint_cases=sum(bool(r["endpoint_count"]) for r in rows), arms={}, paired={})
    for name in ("bm25", "endpoint_rrf"):
        result["arms"][name] = dict(candidate_hits=sum(r["arms"][name]["candidate_hits"] for r in answerable),
                                    budgets={})
        for b in map(str, BUDGETS):
            v = [r["arms"][name]["budgets"][b] for r in answerable]
            result["arms"][name]["budgets"][b] = dict(hits=sum(x["hits"] for x in v),
                                                        whole=sum(x["whole"] for x in v),
                                                        over_budget=sum(r["arms"][name]["budgets"][b]["over_budget"] for r in rows),
                                                        planned_input=sum(r["arms"][name]["budgets"][b]["tokens"] for r in rows))
    for b in map(str, BUDGETS):
        pairs = [(r["arms"]["bm25"]["budgets"][b]["whole"],
                  r["arms"]["endpoint_rrf"]["budgets"][b]["whole"]) for r in answerable]
        result["paired"][b] = dict(repair=sum(not a and c for a,c in pairs),
                                    regress=sum(a and not c for a,c in pairs))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    for mode in ("collect", "audit"):
        p = sub.add_parser(mode)
        for field in ("prepared", "weights", "selection"):
            p.add_argument(field, type=Path)
        if mode == "audit":
            p.add_argument("data", type=Path)
            p.add_argument("--digest", required=True)
    a = parser.parse_args()
    cohort = shards.official_cohort()
    expected = fixed.read_receipts(cohort)
    queries, corpus = qa.dev_inputs(a.prepared)
    fixed.require(set(queries) == set(corpus) == set(expected) == cohort)
    count, _, meter = qa.load_model(a.weights / qa.MODEL, max_calls=0)
    rows = [freeze_case(queries[k], corpus[k], count, expected[k]) for k in sorted(cohort)]
    fixed.require(not any(meter.values()))
    seal = dict(PINS, cohort_sha=shards.cohort_digest(cohort), rows=rows)
    if a.mode == "collect":
        print("ENDPOINT_RAG_FROZEN", private.write_private(a.selection, seal), flush=True)
        return
    fixed.require(qa.sha(a.selection) == a.digest and json.loads(a.selection.read_bytes()) == seal)
    labels = oracle.coordinates(original._sealed(a.data, original.DATASET_SHA256), cohort)
    audited = [audit(row, labels[row["case_id"]]) for row in rows]
    fixed.require(not any(meter.values()))
    for row in audited:
        print("ENDPOINT_RAG_CASE", json.dumps(row, sort_keys=True, allow_nan=False), flush=True)
    print("ENDPOINT_RAG_RESULT", json.dumps(summarize(audited), sort_keys=True, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
