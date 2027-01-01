"""R12-N3c: sealed question-plan/raw-QA comparison, development only.

The plan journal is private and fsynced before either answer dispatch.
No labels are read by collect; the independent scoring process verifies the
seal, journal, cohort and usage before evaluating. Not a delivery service.
"""
import argparse
import asyncio
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from . import v8_active_qa as qa
from . import v8_matched_qa as matched
from . import v8_premise_selection as selection
from . import v8_premise_shadow as shadow
from . import v8_shared_shard as shards
from .v8_shared_qa import usage

ARMS = ("control", "guided")
LIMIT = 3 * shards.SIZE
PINS = dict(matched.PINS, schema="v8-premise-qa/shard/1", call_limit=LIMIT,
            shard_count=shards.SHARDS, formal_gate=False, delivery_authorized=False)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()


def journal_path(output):
    return output.with_name(output.name + ".plans")


def private_write(path, data):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())


def digest_ok(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def validate_row(row, query=None, pool=None):
    """Reject inconsistent plan, shared dispatch or usage claims."""
    require = matched.require
    plan, rec, arms = row["plan"], row["planner"], row["arms"]
    require(set(arms) == set(ARMS) and row["formal_gate"] is False
            and row["delivery_authorized"] is False
            and type(row["shared_reader"]) is bool)
    m = {k: rec[k] for k in matched.METERS}
    require(usage(m) == m and m["calls"] in (0, 1)
            and m["calls"] <= m["input"] <= qa.INPUT*m["calls"]
            and m["output"] <= qa.OUTPUT*m["calls"] and matched.number(rec["ms"]))
    require(rec["status"] in ("valid", "invalid", "over_budget")
            and (rec["status"] == "valid") == (plan is not None)
            and (rec["status"] == "over_budget") == (m["calls"] == 0))
    if m["calls"]:
        require(digest_ok(rec["prompt_sha256"]))
        if query is not None:
            require(rec["prompt_sha256"] == sha256(qa.prompt(selection.PLAN, query, ()).encode()).hexdigest())
    if plan is not None:
        require(type(plan) is dict and set(plan) == {"schema", "query_sha256", "premises", "plan_sha256"}
                and plan["schema"] == "v8-premise-plan/1" and digest_ok(plan["query_sha256"])
                and digest_ok(plan["plan_sha256"])
                and plan["plan_sha256"] == shadow.fingerprint({k: plan[k] for k in
                    ("schema", "query_sha256", "premises")}))
        shadow.validate_plan(plan["premises"])
        if query is not None:
            shadow.bound_plan(query["question"], query["question_date"], plan)
    for name in ARMS:
        a = arms[name]
        u = {k: a[k] for k in matched.METERS}
        require(usage(u) == u and u["calls"] in (0, 1)
                and u["calls"] <= u["input"] <= qa.INPUT*u["calls"]
                and u["output"] <= qa.OUTPUT*u["calls"]
                and a["state"] == "baseline" and a["probes"] == 0
                and len(a["dispatches"]) == u["calls"])
        visible = None if pool is None else set(pool)
        initial = matched.source_ids(a["initial"], visible)
        sent = matched.source_ids(a["sent"], visible)
        require(not sent or a["initial"] == a["sent"])
        matched.answer_fields(a, sent)
        require(a["status"] not in ("hypothesis", "abstain") or u["calls"] == 1)
        if u["calls"]:
            step = a["dispatches"][0]
            require(step["stage"] == "answer" and step["input"] == u["input"]
                    and step["output"] == u["output"] and digest_ok(step["prompt_sha256"]))
            if pool is not None:
                require(step["prompt_sha256"] == sha256(qa.prompt(qa.ANSWER, query,
                    [pool[k] for k in a["sent"]]).encode()).hexdigest())
        require(row["logical"][name] == {k: m[k]+u[k] for k in matched.METERS})
    shared = arms["control"]["initial"] == arms["guided"]["initial"]
    require(shared == row["shared_reader"])
    if shared:
        require(arms["control"] == arms["guided"])
    if plan is None:
        require(shared)
    physical = {k: m[k]+arms["control"][k]+(0 if shared else arms["guided"][k])
                for k in matched.METERS}
    require(row["physical"] == physical and physical["calls"] <= 3)
    return physical


def validate_seal(seal, journal, cohort, shard):
    require = matched.require
    selected = shards.partition(cohort, shard)
    require(all(seal.get(k) == v for k, v in PINS.items())
            and type(seal["shard"]) is int and seal["shard"] == shard and seal["cohort_sha"] == shards.cohort_digest(cohort)
            and tuple(row["case_id"] for row in seal["rows"]) == selected
            and tuple(row["case_id"] for row in journal) == selected)
    total = Counter()
    for row, frozen in zip(seal["rows"], journal, strict=True):
        require(frozen == {k: row[k] for k in ("case_id", "plan", "planner")})
        total.update(validate_row(row))
    require(seal["usage"] == usage(total) and 0 < total["calls"] <= LIMIT)
    return seal["rows"]


async def collect(queries, corpus, count, predict, meter, cohort, shard, freeze):
    matched.require(set(queries) == set(corpus) == set(cohort) and not any(usage(meter).values()))
    rows = []
    for index, key in enumerate(shards.partition(cohort, shard)):
        q = queries[key]
        matched.require(q["case_id"] == key)
        pool = qa.projection(corpus[key], q["question_date"])
        before = usage(meter)
        def guarded(prompt):
            if meter["calls"] >= LIMIT or meter["calls"] - before["calls"] >= 3:
                raise ValueError("premise shard allowance exceeded")
            return predict(prompt)
        def checkpoint(plan, receipt):
            freeze(dict(case_id=key, plan=plan, planner=receipt))
        result = await selection.run_pair(q, pool, count, guarded,
            guided_first=bool((index + shard) % 2), freeze_plan=checkpoint)
        row = dict(case_id=key, **result)
        expected = validate_row(row, q, pool)
        matched.require(expected == {k: meter[k]-before[k] for k in matched.METERS})
        rows.append(row)
        print("PREMISE_QA_CASE", shard, index+1, usage(meter), flush=True)
    return dict(PINS, shard=shard, cohort_sha=shards.cohort_digest(cohort),
                rows=rows, usage=usage(meter))


async def collect_main(prepared, weights, output, shard):
    cohort = shards.official_cohort()
    shards.partition(cohort, shard)
    queries, corpus = qa.dev_inputs(prepared)
    output = matched.reserve_output(output, pins=dict(PINS, shard=shard))
    journal = journal_path(output)
    with os.fdopen(os.open(journal, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        def freeze(value):
            file.write(encode(value)+b"\n")
            file.flush()
            os.fsync(file.fileno())
        count, predict, meter = qa.load_model(weights / qa.MODEL, max_calls=100)
        seal = await collect(queries, corpus, count, predict, meter, cohort, shard, freeze)
    raw_journal = journal.read_bytes()
    seal["journal_sha"] = sha256(raw_journal).hexdigest()
    validate_seal(seal, [json.loads(line) for line in raw_journal.splitlines()], cohort, shard)
    raw = encode(seal)
    private_write(output, raw)
    print("PREMISE_QA_PREDICTIONS", shard, sha256(raw).hexdigest(), seal["usage"], flush=True)


def read_seal(prediction, digest, cohort, shard):
    raw = prediction.read_bytes()
    matched.require(sha256(raw).hexdigest() == digest)
    seal = json.loads(raw)
    journal = journal_path(prediction).read_bytes()
    matched.require(sha256(journal).hexdigest() == seal["journal_sha"])
    validate_seal(seal, [json.loads(line) for line in journal.splitlines()], cohort, shard)
    return seal


def score_main(prediction, digest, data, shard, *, upstream=None, judge_weights=None):
    from . import v8_matched_score as scorer
    original = scorer.original
    matched.require((upstream is None) == (judge_weights is None))
    cohort = shards.official_cohort()
    seal = read_seal(prediction, digest, cohort, shard)
    truth, required = {}, {}
    for gold in original._sealed(data, qa.DATASET_SHA256):
        key = "case-" + original.stable(gold["question_id"])[:24]
        if key in cohort:
            matched.require(key not in truth)
            truth[key] = gold
            abstain = "_abs" in gold["question_id"]
            ids, lost = (set(), 0) if abstain else original.labelled_turn_ids(gold)
            matched.require(not lost and (abstain or bool(ids)))
            required[key] = ids
    matched.require(set(truth) == cohort and sum("_abs" in g["question_id"] for g in truth.values()) == 6
                    and sum(map(len, required.values())) == 79)
    # Complete structural checks before the first judge call.
    prepared = []
    for row in seal["rows"]:
        key = row["case_id"]
        gold = truth[key]
        q = dict(case_id=key, question=gold["question"],
                 question_date=original.timestamp(gold["question_date"]))
        validate_row(row, q)
        abstain = "_abs" in gold["question_id"]
        visible = original._visible(gold)
        arms = {name: original._arm("bm25_full", a, visible, required[key],
                    None if abstain else gold["answer"]) for name, a in row["arms"].items()}
        prepared.append((row, gold, abstain, arms))
    judge = scorer.pinned_judge(upstream, judge_weights, limit=2*shards.SIZE) if upstream is not None else None
    for row, gold, abstain, arms in prepared:
        cache = {}
        for name, a in row["arms"].items():
            status = a["status"]
            verdict = "no_delivery"
            if judge is not None and status in ("hypothesis", "abstain"):
                value = a["private_answer"] if status == "hypothesis" else "ABSTAIN"
                key = (status, value)
                if key not in cache:
                    try:
                        yes, valid = judge((gold["question_type"], gold["question"], gold["answer"],
                                            value, abstain, None), "official")
                    except ValueError as exc:
                        if str(exc) not in ("calibration allowance exceeded", "reserved control token"):
                            raise
                        yes, valid = None, "unresolved"
                    cache[key] = ("yes" if yes else "no") if valid == "valid" and type(yes) is bool else "unresolved"
                verdict = cache[key]
            if judge is not None:
                arms[name]["verdict"] = verdict
                arms[name]["strict"] = int(verdict == "yes" and
                                            status == ("abstain" if abstain else "hypothesis"))
            arms[name]["logical"] = row["logical"][name]
        diag = dict(case_id=row["case_id"], abstain=abstain, category=gold["question_type"],
                    required=len(required[row["case_id"]]), planner_status=row["planner"]["status"],
                    planner_ms=row["planner"]["ms"], shared_reader=row["shared_reader"],
                    arms=arms)
        print("PREMISE_QA_VERDICT" if judge else "PREMISE_QA_COVERAGE", json.dumps(diag, allow_nan=False), flush=True)
    summary = dict(protocol=PINS["schema"], shard=shard, n=len(prepared),
                   cohort_sha=seal["cohort_sha"], prediction_sha=digest, reader_usage=seal["usage"],
                   judge_usage=judge.ledger() if judge else None, formal_gate=False, qa_accuracy=None,
                   actual_cost=None, latency_scope="shared_execution_not_standalone")
    print("PREMISE_QA_RESULT" if judge else "PREMISE_QA_CONTROL", json.dumps(summary, allow_nan=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    a = sub.add_parser("collect")
    for key in ("prepared", "weights", "output"):
        a.add_argument(key, type=Path)
    a.add_argument("--shard", type=int, required=True)
    b = sub.add_parser("score")
    b.add_argument("prediction", type=Path)
    b.add_argument("digest")
    b.add_argument("data", type=Path)
    b.add_argument("--shard", type=int, required=True)
    b.add_argument("--upstream", type=Path)
    b.add_argument("--judge-weights", type=Path)
    args = vars(parser.parse_args())
    if args.pop("action") == "collect":
        asyncio.run(collect_main(**args))
    else:
        score_main(**args)


if __name__ == "__main__":
    main()
