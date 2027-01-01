"""R12 same-pool pair-completion preflight. No Reader or evaluator calls.

Three arms share the same visible BM25 top-64 and full ANSWER template.
A: full lexical packing; B: common lexical core + lexical fill;
C: the same core + eligible original adjacency partners + lexical fill.
Adjacency is a hypothesis, not proof of semantic support. This module has
no production delivery authority and does not change frozen retrieval runs.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from . import v8_active_qa as qa
from .v8_retrieval_qa import DEPTH, checked_rank

ARMS = ("full", "lexical", "relation")
LIMITS = (256, 512, 1024)


def _partners(record, allowed):
    """Only original user/assistant neighbors wholly inside the ranked pool."""
    pairs, seen = {}, set()
    for session in record["sessions"]:
        source = session["source_id"]
        if source in seen:
            raise ValueError("ambiguous session identity")
        seen.add(source)
        turns = session["turns"]
        for i in range(len(turns) - 1):
            if (turns[i]["role"], turns[i + 1]["role"]) != ("user", "assistant"):
                continue
            left, right = f"{source}.t{i:04d}", f"{source}.t{i+1:04d}"
            if left in allowed and right in allowed:
                pairs[left], pairs[right] = right, left
    return pairs


def _digest(text):
    return sha256(text.encode()).hexdigest()


def plan_case(query, record, count, *, limit=1024, core_limit=768):
    """Return IDs, prompt digests and complete-input counts, never raw texts."""
    if (set(query) != {"case_id", "question", "question_date"}
            or query["case_id"] != record.get("case_id")
            or type(limit) is not int or limit not in LIMITS
            or type(core_limit) is not int or not 0 < core_limit < limit):
        raise ValueError("invalid blind input or budget")

    def meter(prompt):
        n = count(prompt)
        if type(n) is not int or n <= 0:
            raise ValueError("invalid tokenizer count")
        return n

    pool = qa.projection(record, query["question_date"])
    visible = tuple(pool[k] for k in sorted(pool))
    ranked = checked_rank(qa.bm25(query["question"], visible, DEPTH), pool)
    # Scope is the frozen ranked set, not the whole visible history.
    candidates = {k: pool[k] for k in ranked}
    partners = _partners(record, set(candidates))

    def render(keys):
        return qa.prompt(qa.ANSWER, query, [candidates[k] for k in keys])

    empty = meter(render(()))
    core = (qa.pack(query, candidates, ranked, meter, core_limit)
            if empty <= core_limit else ())
    full = lexical = relation = ()
    if empty <= limit:
        full = qa.pack(query, candidates, ranked, meter, limit)
        lexical = qa.pack(query, candidates, ranked, meter, limit, prefix=core)
        # Complete eligible pairs anchored in the fixed core, then use the
        # exact lexical fallback. No new candidates, no core replacement.
        priority = tuple(dict.fromkeys(partners[k] for k in core if k in partners))
        relation = qa.pack(query, candidates, (*priority, *ranked), meter,
                           limit, prefix=core)

    plans = {}
    for name, keys in zip(ARMS, (full, lexical, relation), strict=True):
        prompt = render(keys)
        n = meter(prompt)
        if (len(keys) > 24 or len(set(keys)) != len(keys)
                or not set(keys) <= set(ranked)
                or (keys and n > limit)
                or (name != "full" and keys[:len(core)] != core)):
            raise ValueError("packet or common core drift")
        status = "ready" if keys else ("over_budget" if empty > limit or ranked else "no_evidence")
        plans[name] = dict(packet=list(keys), prompt_tokens=n, status=status,
                           prompt_sha256=_digest(prompt))
    left, right = plans["lexical"], plans["relation"]
    comparable = left["status"] == right["status"] == "ready"
    membership_changed = set(left["packet"]) != set(right["packet"])
    prompt_changed = left["prompt_sha256"] != right["prompt_sha256"]
    return dict(case_id=query["case_id"], ranked=list(ranked), core=list(core),
                core_tokens=meter(render(core)), empty_tokens=empty, arms=plans,
                comparable=comparable, membership_changed=membership_changed,
                prompt_changed=prompt_changed,
                added=[k for k in right["packet"] if k not in left["packet"]],
                displaced=[k for k in left["packet"] if k not in right["packet"]])


def preflight(prepared, count, *, limit=1024, core_limit=768):
    """Use only the frozen 50-case blind development projection."""
    queries, corpus = qa.dev_inputs(prepared)
    if len(queries) != 50 or set(queries) != set(corpus):
        raise ValueError("development cohort mismatch")
    rows = [plan_case(queries[k], corpus[k], count, limit=limit, core_limit=core_limit)
            for k in sorted(queries)]
    if [r["case_id"] for r in rows] != sorted(queries):
        raise ValueError("development case identity drift")
    summary = dict(
        cases=len(rows),
        comparable=sum(r["comparable"] for r in rows),
        membership_changed=sum(r["comparable"] and r["membership_changed"] for r in rows),
        order_only_changed=sum(r["comparable"] and r["prompt_changed"]
                               and not r["membership_changed"] for r in rows),
        identical=sum(r["comparable"] and not r["prompt_changed"] for r in rows),
        no_core=sum(not r["core"] for r in rows),
        ready={a: sum(r["arms"][a]["status"] == "ready" for r in rows) for a in ARMS},
        logical_ready_prompts=sum(r["arms"][a]["status"] == "ready"
                                  for r in rows for a in ARMS),
        distinct_ready_prompts=sum(len({v["prompt_sha256"] for v in r["arms"].values()
                                        if v["status"] == "ready"}) for r in rows),
        reader_calls=0,
    )
    return dict(schema="v8-relation-preflight/1", dataset=qa.DATASET_SHA256,
                revision=qa.REVISION, weight_sha=qa.WEIGHTS, template_sha=qa.TEMPLATE,
                input_limit=limit, core_limit=core_limit, summary=summary, rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepared", required=True, type=Path)
    parser.add_argument("--weights", required=True, type=Path)
    parser.add_argument("--limit", type=int, choices=LIMITS, default=1024)
    parser.add_argument("--core-limit", type=int)
    args = parser.parse_args()
    core = args.core_limit if args.core_limit is not None else args.limit * 3 // 4
    if not 0 < core < args.limit:
        parser.error("core-limit must be strictly inside the full input limit")
    # Verify the exact existing Reader tokenizer; never call predict.
    count, _, physical = qa.load_model(args.weights / qa.MODEL, max_calls=100)
    report = preflight(args.prepared, count, limit=args.limit, core_limit=core)
    if any(physical.values()):
        raise ValueError("preflight unexpectedly generated model output")
    print(json.dumps(dict(report["summary"], input_limit=args.limit, core_limit=core,
                          seal_sha256=_digest(json.dumps(report, sort_keys=True)),
                          weight_sha=qa.WEIGHTS, template_sha=qa.TEMPLATE), sort_keys=True))


if __name__ == "__main__":
    main()
