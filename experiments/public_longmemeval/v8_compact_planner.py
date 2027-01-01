"""R12-N3d compact-only development diagnostic. No Reader or paid judge.

Historical legacy diagnostics are reused, not re-inferred. A frozen proposed
packet is not a delivered packet or proof of semantic sufficiency.
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from . import v8_active_qa as qa
from . import v8_matched_qa as matched
from . import v8_premise_selection as selection
from . import v8_premise_shadow as shadow
from . import v8_premise_qa as sealed
from . import v8_shared_shard as shards
from .v8_shared_qa import usage

LIMIT = 50
PINS = dict(matched.PINS, schema="v8-compact-planner/1", call_limit=LIMIT,
            planner_format="compact", formal_gate=False, delivery_authorized=False)


def validate(seal, cohort, queries=None, visible=None):
    require = matched.require
    shards.partition(cohort, 0)
    require(all(seal.get(k) == v for k, v in PINS.items())
            and seal["cohort_sha"] == shards.cohort_digest(cohort)
            and tuple(row["case_id"] for row in seal["rows"]) == tuple(sorted(cohort)))
    totals = Counter()
    for row in seal["rows"]:
        rec, plan, finish = row["planner"], row["plan"], row["finish"]
        u = {k: rec[k] for k in matched.METERS}
        require(usage(u) == u and u["calls"] in (0, 1)
                and u["calls"] <= u["input"] <= qa.INPUT*u["calls"]
                and 0 <= u["output"] <= qa.OUTPUT*u["calls"]
                and matched.number(rec["ms"]))
        require(rec["status"] in ("valid", "invalid", "over_budget")
                and (rec["status"] == "valid") == (plan is not None)
                and (rec["status"] == "over_budget") == (u["calls"] == 0))
        require(finish in ("stop", "length", "other") if u["calls"]
                else finish == "not_called")
        require(plan is None or finish == "stop")
        key = row["case_id"]
        q = None if queries is None else queries[key]
        if u["calls"]:
            require(sealed.digest_ok(rec["prompt_sha256"]))
            if q is not None:
                require(rec["prompt_sha256"] == sha256(
                    qa.prompt(selection.COMPACT_PLAN, q, ()).encode()).hexdigest())
        if plan is not None:
            require(plan["schema"] == "v8-premise-plan/1"
                    and plan["plan_sha256"] == shadow.fingerprint(
                    {k: plan[k] for k in ("schema", "query_sha256", "premises")}))
            shadow.validate_plan(plan["premises"])
            if q is not None:
                shadow.bound_plan(q["question"], q["question_date"], plan)
        require(set(row["packets"]) == {"control", "guided"})
        for packet in row["packets"].values():
            matched.source_ids(packet["ids"], None if visible is None else visible[key])
            require(type(packet["tokens"]) is int and 0 < packet["tokens"] <= qa.INPUT)
        if plan is None:
            require(row["packets"]["control"] == row["packets"]["guided"])
        totals.update(u)
    require(seal["usage"] == usage(totals) and 0 < totals["calls"] <= LIMIT)
    return seal["rows"]


def collect(queries, corpus, count, predict, meter, observations, cohort):
    matched.require(set(queries) == set(corpus) == set(cohort)
                    and not any(usage(meter).values()) and not observations)
    shards.partition(cohort, 0)
    rows, visible = [], {}
    for key in sorted(cohort):
        q = queries[key]
        matched.require(set(q) == {"case_id", "question", "question_date"}
                        and q["case_id"] == key)
        before, obs_before = usage(meter), len(observations)
        def guarded(prompt):
            matched.require(meter["calls"] < LIMIT
                            and meter["calls"] == before["calls"])
            return predict(prompt)
        plan, rec = selection.question_plan(q, count, guarded, planner_format="compact")
        delta = {k: meter[k]-before[k] for k in matched.METERS}
        matched.require(delta == {k: rec[k] for k in matched.METERS}
                        and len(observations)-obs_before == rec["calls"])
        finish = "not_called"
        if rec["calls"]:
            obs = observations[-1]
            finish = obs["finish_reason"]
            matched.require(obs["call_index"] == meter["calls"]
                            and obs["input"] == rec["input"] and obs["output"] == rec["output"]
                            and obs["adapter_discarded"] == (finish != "stop"))
        pool = qa.projection(corpus[key], q["question_date"])
        visible[key] = set(pool)
        orders = dict(control=qa.bm25(q["question"], list(pool.values()), 64),
                      guided=selection.premise_order(q, pool, plan))
        packets = {}
        for name, order in orders.items():
            ids = qa.pack(q, pool, order, count, qa.INPUT)
            tokens = count(qa.prompt(qa.ANSWER, q, [pool[k] for k in ids]))
            packets[name] = dict(ids=list(ids), tokens=tokens)
        rows.append(dict(case_id=key, plan=plan, planner=rec,
                         finish=finish, packets=packets))
    result = dict(PINS, cohort_sha=shards.cohort_digest(cohort), rows=rows,
                  usage=usage(meter))
    validate(result, cohort, queries, visible)
    return result


def collect_main(prepared, weights, output):
    cohort = shards.official_cohort()
    queries, corpus = qa.dev_inputs(prepared)
    output = matched.reserve_output(output, pins=PINS)
    observations = []
    count, predict, meter = qa.load_model(weights / qa.MODEL, max_calls=100,
                                          receipt_observer=observations.append)
    result = collect(queries, corpus, count, predict, meter, observations, cohort)
    raw = sealed.encode(result)
    sealed.private_write(output, raw)
    matched.require(output.read_bytes() == raw)
    print("COMPACT_PLAN_FROZEN", sha256(raw).hexdigest(), result["usage"], flush=True)


def score_main(prediction, digest, data):
    from . import v8_active_score as original
    raw = prediction.read_bytes()
    matched.require(sha256(raw).hexdigest() == digest)
    result = json.loads(raw)
    cohort = shards.official_cohort()
    validate(result, cohort)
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
    queries = {k: dict(case_id=k, question=g["question"],
                       question_date=original.timestamp(g["question_date"])) for k, g in truth.items()}
    visible = {k: original._visible(g) for k, g in truth.items()}
    rows = validate(result, cohort, queries, visible)
    for row in rows:
        key, rec = row["case_id"], row["planner"]
        need, packets = required[key], row["packets"]
        diag = dict(case_id=key, required=len(need), status=rec["status"],
                    finish=row["finish"], input=rec["input"], output=rec["output"],
                    same_packet=packets["control"]["ids"] == packets["guided"]["ids"],
                    arms={name: dict(covered=len(need & set(p["ids"])),
                                     packed_tokens=p["tokens"]) for name, p in packets.items()})
        print("COMPACT_PLAN_DIAG", json.dumps(diag, allow_nan=False), flush=True)
    print("COMPACT_PLAN_RESULT", json.dumps(dict(protocol=PINS["schema"], n=len(rows),
          cohort_sha=result["cohort_sha"], prediction_sha=digest, usage=result["usage"],
          semantic_completeness=None, qa_accuracy=None, actual_cost=None,
          formal_gate=False, delivery_authorized=False)), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    a = sub.add_parser("collect")
    for key in ("prepared", "weights", "output"):
        a.add_argument(key, type=Path)
    b = sub.add_parser("score")
    b.add_argument("prediction", type=Path)
    b.add_argument("digest")
    b.add_argument("data", type=Path)
    args = vars(parser.parse_args())
    if args.pop("action") == "collect":
        collect_main(**args)
    else:
        score_main(**args)


if __name__ == "__main__":
    main()
