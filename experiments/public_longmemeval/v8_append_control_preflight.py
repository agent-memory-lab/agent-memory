"""Frozen fixed-initial-packet append control, not a semantic selector or QA score."""
import argparse
import json
from pathlib import Path

from . import v8_active_qa as qa
from . import v8_active_score as original
from . import v8_fixed_reader_preflight as fixed
from . import v8_reader_oracle_preflight as oracle
from . import v8_reader_oracle_qa as private
from . import v8_shared_shard as shards

BUDGETS = (512, 1024, 2048)
PINS = dict(schema="v8-fixed-append-control/1", budgets=list(BUDGETS),
            depth=64, receipt_sha256=fixed.RECEIPT_SHA256,
            dataset=qa.DATASET_SHA256, revision=qa.REVISION,
            weight_sha=qa.WEIGHTS, template_sha=qa.TEMPLATE,
            generation_calls=0, formal_gate=False, delivery_authorized=False)


def packet(query, pool, keys, count, limit):
    text = qa.prompt(qa.ANSWER, query, [pool[k] for k in keys])
    tokens = count(text)
    fixed.require(type(tokens) is int and 0 < tokens <= limit)
    return dict(keys=list(keys), tokens=tokens, sha256=fixed.digest(text))


def append_control(query, pool, ranked, count, limit, prefix):
    """Preserve the exact initial packet; never treat it as verified premises."""
    fixed.require(type(prefix) is tuple and len(prefix) <= 24
                  and len(set(prefix)) == len(prefix)
                  and all(k in pool and len(pool[k].text) <= 4096 for k in prefix))
    packet(query, pool, prefix, count, limit)
    keys = qa.pack(query, pool, ranked, count, limit, prefix=prefix)
    fixed.require(keys[:len(prefix)] == prefix)
    return keys


def freeze_case(query, record, count, expected):
    restored = fixed.restore_case(query, record, count, expected)
    pool = qa.projection(record, query["question_date"])
    ranked = tuple(qa.bm25(query["question"], [pool[k] for k in sorted(pool)], 64))
    direct, append = {}, {}
    prefix = ()
    for limit in BUDGETS:
        keys = qa.pack(query, pool, ranked, count, limit)
        direct[str(limit)] = packet(query, pool, keys, count, limit)
        prefix = keys if limit == 512 else append_control(query, pool, ranked, count, limit, prefix)
        append[str(limit)] = packet(query, pool, prefix, count, limit)
    fixed.require(direct["512"]["sha256"] == restored["original_prompt_sha256"]
                  and direct["512"] == append["512"])
    return dict(case_id=query["case_id"], ranked=list(ranked), direct=direct, append=append)


def audit(row, required):
    ids = set(required or ())
    by = {}
    for limit in map(str, BUDGETS):
        a, b = row["direct"][limit], row["append"][limit]
        x, y = set(a["keys"]), set(b["keys"])
        by[limit] = dict(direct_hits=len(x & ids), append_hits=len(y & ids),
                         direct_whole=bool(ids) and ids <= x,
                         append_whole=bool(ids) and ids <= y,
                         direct_tokens=a["tokens"], append_tokens=b["tokens"],
                         direct_only=len(x-y), append_only=len(y-x),
                         same_packet=a["sha256"] == b["sha256"])
    return dict(case_id=row["case_id"], refusal=required is None, required=len(ids),
                candidate_hits=len(ids & set(row["ranked"])), budgets=by)


def summarize(rows):
    fixed.require(len(rows) == len({r["case_id"] for r in rows}) == 50
                  and sum(r["refusal"] for r in rows) == 6
                  and sum(r["required"] for r in rows) == 79)
    result = dict(PINS, n=50, answerable=44, required=79, qa_accuracy=None,
                  candidate_hits=sum(r["candidate_hits"] for r in rows), budgets={})
    # Prior real R10h control is independently reproduced, not silently changed.
    for limit, hits, whole, tokens in (("512",47,21,24713),
                                        ("1024",51,26,50304),
                                        ("2048",57,28,101366)):
        v = [r["budgets"][limit] for r in rows]
        fixed.require(sum(r["direct_hits"] for r in v) == hits
                      and sum(r["direct_whole"] for r in v) == whole
                      and sum(r["direct_tokens"] for r in v) == tokens)
        result["budgets"][limit] = dict(
            direct_hits=hits, direct_whole=whole, direct_tokens=tokens,
            append_hits=sum(r["append_hits"] for r in v),
            append_whole=sum(r["append_whole"] for r in v),
            append_tokens=sum(r["append_tokens"] for r in v),
            repair=sum(not r["direct_whole"] and r["append_whole"] for r in v),
            regress=sum(r["direct_whole"] and not r["append_whole"] for r in v),
            changed=sum(not r["same_packet"] for r in v))
    fixed.require(result["candidate_hits"] == 74)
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
        print("APPEND_CONTROL_FROZEN", private.write_private(a.selection, seal), flush=True)
        return
    fixed.require(qa.sha(a.selection) == a.digest and json.loads(a.selection.read_bytes()) == seal)
    labels = oracle.coordinates(original._sealed(a.data, original.DATASET_SHA256), cohort)
    audited = [audit(row, labels[row["case_id"]]) for row in rows]
    fixed.require(not any(meter.values()))
    result = summarize(audited)
    for row in audited:
        print("APPEND_CONTROL_CASE", json.dumps(row, sort_keys=True, allow_nan=False), flush=True)
    print("APPEND_CONTROL_RESULT", json.dumps(result, sort_keys=True, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
