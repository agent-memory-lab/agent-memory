"""R12-R5a: restore historical R3 blind BM25 packets before any new Reader.

No model generation, no labels in receipt projection, no changes to retrieval.
Failure of any of the 50 request identities blocks the entire comparison.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

from . import v8_active_qa as qa
from . import v8_shared_shard as shards
from . import v8_reader_oracle_qa as private
from . import v8_source_support_capture as capture

RECEIPTS = Path(__file__).with_name("v8_r3_fixed_reader_receipts.json")
RECEIPT_SHA256 = "c790fffdd5e858f4a5fccc7e3e21740663dd0ff00a59146bd03f703375b1fd24"
LIMIT = capture.LIMIT


def require(ok):
    if not ok:
        raise ValueError("fixed Reader evidence identity mismatch")


def digest(value):
    return sha256(value.encode()).hexdigest()


def read_receipts(cohort):
    raw = RECEIPTS.read_bytes()
    require(sha256(raw).hexdigest() == RECEIPT_SHA256)
    value = json.loads(raw)
    require(set(value) == {"schema", "run_id", "shards", "rows"}
            and value["schema"] == "v8-r3-fixed-reader-receipts/1"
            and value["run_id"] == 52364086437
            and [s["job_id"] for s in value["shards"]] == [161963191374, 161963190853]
            and all(s["cohort_sha"] == shards.cohort_digest(cohort)
                    and re.fullmatch(r"[a-f0-9]{64}", s["prediction_sha"])
                    for s in value["shards"]))
    rows = value["rows"]
    require(len(rows) == 50 and [r["case_id"] for r in rows] == sorted(cohort))
    for row in rows:
        require(set(row) == {"case_id", "prompt_sha256", "input"}
                and re.fullmatch(r"[a-f0-9]{64}", row["prompt_sha256"])
                and type(row["input"]) is int and 0 < row["input"] <= LIMIT)
    return {r["case_id"]: r for r in rows}


def restore_case(query, record, count, expected):
    require(query["case_id"] == record["case_id"] == expected["case_id"])
    pool = qa.projection(record, query["question_date"])
    ranked = qa.bm25(query["question"], [pool[k] for k in sorted(pool)], 64)
    keys = qa.pack(query, pool, ranked, count, LIMIT)
    require(bool(keys) and len(set(keys)) == len(keys))
    rows = [pool[k] for k in keys]
    prompt = qa.prompt(qa.ANSWER, query, rows)
    n = count(prompt)
    require(type(n) is int and 0 < n <= LIMIT and n == expected["input"]
            and digest(prompt) == expected["prompt_sha256"])
    return dict(case_id=query["case_id"], question=query["question"],
                date=query["question_date"], evidence=[
                    dict(source_id=k, date=r.occurred_at, text=r.text)
                    for k, r in zip(keys, rows, strict=True)],
                original_prompt_sha256=digest(prompt), original_input=n)


def restore_all(queries, corpus, count, expected, cohort):
    require(set(queries) == set(corpus) == set(expected) == set(cohort)
            and len(cohort) == 50)
    return [restore_case(queries[k], corpus[k], count, expected[k])
            for k in sorted(cohort)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prepared", type=Path)
    parser.add_argument("weights", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    cohort = shards.official_cohort()
    expected = read_receipts(cohort)
    queries, corpus = qa.dev_inputs(args.prepared)
    count, _, meter = qa.load_model(args.weights / qa.MODEL, max_calls=0)
    rows = restore_all(queries, corpus, count, expected, cohort)
    require(not any(capture.meter(meter).values()))
    # Private whole packets must never be logged or uploaded. Only seal metadata.
    seal = dict(schema="v8-fixed-reader-packets/1", receipt_sha256=RECEIPT_SHA256,
                cohort_sha=shards.cohort_digest(cohort), rows=rows,
                generation_calls=0, formal_gate=False)
    result = private.write_private(args.output, seal)
    print("FIXED_READER_PREFLIGHT", result, len(rows),
          sum(r["original_input"] for r in rows), "generation_calls=0", flush=True)


if __name__ == "__main__":
    main()
