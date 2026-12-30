"""Private R12-P3b judge handoff. Source support and official QA stay separate."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter

from . import v8_source_support_probe as support

ARMS = ("control", "guided")
VIEWS = ("full", "cited", "correctness")
MAX_CALLS = 150


def require(ok):
    if not ok:
        raise ValueError("invalid private source-support batch")


def request_id(case_id, axis, payload):
    return sha256(support.canonical(dict(case_id=case_id, axis=axis, payload=payload)).encode()).hexdigest()


def validate_views(requests, row, arm):
    """Bind all judge views to one proposal and preserve cited source order.

    Individual request hashes alone cannot establish cross-view identity.
    This checks the private scoring handoff, not semantic entailment.
    """
    refs = arm["requests"]
    status = arm["proposal_status"]
    if status not in ("hypothesis", "abstain"):
        return
    official = requests[refs["correctness"]]["payload"]
    require(official[4] is row["abstain"])
    if "category" in row:
        require(official[0] == row["category"])
    if status == "abstain":
        require(official[3] == "ABSTAIN")
        return
    full = requests[refs["full"]]["payload"]
    cited = requests[refs["cited"]]["payload"]
    require(full["question"] == cited["question"]
            and full["answer"] == cited["answer"] == official[3])
    # The original probe also accepts plain questions; production exports
    # include the as-of date in a canonical JSON envelope.
    question = full["question"]
    if question != official[1]:
        try:
            envelope = json.loads(question)
        except (ValueError, TypeError):
            require(False)
        require(type(envelope) is dict and set(envelope) == {"question", "as_of"}
                and envelope["question"] == official[1]
                and type(envelope["as_of"]) is str and bool(envelope["as_of"]))
    remaining = iter(full["evidence"])
    for record in cited["evidence"]:
        require(any(candidate == record for candidate in remaining))


def validate(batch, arms=ARMS):
    require(tuple(arms) in (ARMS, ("alternate",)))
    require(batch["schema"] == "v8-support-judge-batch/1"
            and batch["shard"] in (0,1) and len(batch["rows"]) == 25
            and len({r["case_id"] for r in batch["rows"]}) == 25
            and len(batch["requests"]) <= MAX_CALLS)
    requests, used = batch["requests"], set()
    for key, req in requests.items():
        require(set(req) == {"case_id","axis","payload"}
                and req["axis"] in (support.AXIS,"official")
                and key == request_id(**req))
        p = req["payload"]
        if req["axis"] == support.AXIS:
            require(type(p) is dict and set(p) == {"question","evidence","answer"}
                    and type(p["evidence"]) in (tuple,list))
            support.payload(dict(p,evidence=tuple(p["evidence"])),support.AXIS)
        else:
            require(type(p) in (tuple,list) and len(p) == 6 and p[-1] is None
                    and type(p[4]) is bool)
    for r in batch["rows"]:
        require(set(r["arms"]) == set(arms) and type(r["abstain"]) is bool)
        for a in r["arms"].values():
            require(set(a["requests"]) == set(VIEWS))
            status = a["proposal_status"]
            require(status in ("absent","invalid","abstain","hypothesis"))
            for view, key in a["requests"].items():
                expected = status == "hypothesis" if view != "correctness" else status in ("hypothesis","abstain")
                require((key is not None) == expected)
                if key is not None:
                    require(key in requests and requests[key]["case_id"] == r["case_id"]
                            and requests[key]["axis"] == ("official" if view == "correctness" else support.AXIS))
                    used.add(key)
            validate_views(requests, r, a)
    require(used == set(requests))
    return requests


def evaluate(batch, classify, usage, arms=ARMS, *, max_input=768):
    require(type(max_input) is int and max_input in (768, 3072))
    requests = validate(batch, arms=arms)
    receipts = {}
    meter = lambda: {k:usage.get(k,0) for k in ("calls","input","output")}
    require(not any(meter().values()))
    for key, req in requests.items():
        p = req["payload"]
        if req["axis"] == support.AXIS:
            p = dict(p,evidence=tuple(p["evidence"]))
        before = meter()
        t = perf_counter()
        try:
            yes, status = classify(p,req["axis"])
        except ValueError as exc:
            if str(exc) not in ("calibration allowance exceeded","reserved control token"):
                raise
            yes,status = None,"blocked"
        cost = {k:v-before[k] for k,v in meter().items()}
        require(cost["calls"] in (0,1) and cost["calls"] <= cost["input"] <= max_input*cost["calls"]
                and 0 <= cost["output"] <= 256*cost["calls"]
                and (status == "blocked") == (cost["calls"] == 0))
        verdict = ("yes" if yes else "no") if status == "valid" and type(yes) is bool else "unresolved"
        receipts[key] = dict(verdict=verdict,status=status,ms=1000*(perf_counter()-t),**cost)
    rows = []
    for r in batch["rows"]:
        out = {k:v for k,v in r.items() if k != "arms"}
        out["arms"] = {}
        for name,a in r["arms"].items():
            b = {k:v for k,v in a.items() if k != "requests"}
            refs = a["requests"]
            b["views"] = {view: receipts[key] if key else None for view,key in refs.items()}
            verdict = lambda view: b["views"][view]["verdict"] if b["views"][view] else "not_applicable"
            correct = verdict("correctness")
            expected = "abstain" if r["abstain"] else "hypothesis"
            b["strict"] = correct if a["proposal_status"] == expected else "no"
            b["supported_correct"] = (not r["abstain"] and b["strict"] == "yes"
                                      and verdict("full") == verdict("cited") == "yes")
            b["support_conflict"] = verdict("full") == "no" and verdict("cited") == "yes"
            logical = Counter()
            for key in refs.values():
                if key:
                    logical.update({k:receipts[key][k] for k in ("calls","input","output")})
            b["logical_judge_usage"] = dict(logical)
            out["arms"][name] = b
        rows.append(out)
    require(meter() == {k:sum(r[k] for r in receipts.values()) for k in meter()})
    result = dict(shard=batch["shard"], cohort_sha=batch["cohort_sha"], prediction_sha=batch["prediction_sha"],
                  n=len(rows), reader_usage=batch["reader_usage"], judge_usage=meter(),
                  distinct_judge_requests=len(receipts), arms={}, formal_gate=False,
                  qa_accuracy=None, actual_cost=None)
    for name in arms:
        a = [r["arms"][name] for r in rows]
        result["arms"][name] = dict(strict_yes=sum(x["strict"]=="yes" for x in a),
            unresolved=sum(x["strict"]=="unresolved" for x in a),
            supported_correct=sum(x["supported_correct"] for x in a),
            support_conflict=sum(x["support_conflict"] for x in a),
            full_supported=sum(bool(x["views"]["full"] and x["views"]["full"]["verdict"]=="yes") for x in a),
            cited_supported=sum(bool(x["views"]["cited"] and x["views"]["cited"]["verdict"]=="yes") for x in a),
            wrong_refusal=sum(not r["abstain"] and x["proposal_status"]=="abstain" for r,x in zip(rows,a)),
            wrong_answer_on_refusal=sum(r["abstain"] and x["proposal_status"]=="hypothesis" for r,x in zip(rows,a)))
    if tuple(arms) == ARMS:
        result["paired"] = dict(repaired=sum(r["arms"]["guided"]["strict"]=="yes" and r["arms"]["control"]["strict"]!="yes" for r in rows),
                            regressed=sum(r["arms"]["guided"]["strict"]!="yes" and r["arms"]["control"]["strict"]=="yes" for r in rows))
    return rows,result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch",type=Path)
    parser.add_argument("digest")
    parser.add_argument("upstream",type=Path)
    parser.add_argument("weights",type=Path)
    args = parser.parse_args()
    raw = args.batch.read_bytes()
    require(sha256(raw).hexdigest()==args.digest)
    batch = json.loads(raw)
    requests = validate(batch)
    from . import v8_gpt_oss_obligation_judge as runner
    from . import v8_gpt_oss_official_probe as official
    require(runner.WEIGHT == support.WEIGHT)
    policy = official.load_prompt(args.upstream)
    def prompt_builder(p,axis):
        return support.payload(p,axis) if axis == support.AXIS else official.build_payload(policy,p,axis)
    # No evaluator metadata/strategy names enter source support requests.
    classify, usage = runner.open_classifier(args.weights,MAX_CALLS,prompt_builder,case_sensitive=False)
    rows,result = evaluate(batch,classify,usage)
    for r in rows:
        print("SUPPORT_QA_VERDICT",support.canonical(r),flush=True)
    print("SUPPORT_QA_RESULT",support.canonical(result),flush=True)


if __name__ == "__main__":
    main()
