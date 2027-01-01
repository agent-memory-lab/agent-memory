"""Offline paired diagnostics for two independently exported, text-free receipts.

Freeze the evaluator contract and its canonical SHA-256 before unblinding. Its
cases bind the split, conversation clusters and expected refusal states. Policy
digests cover the strong raw-RAG configuration and the challenger respectively.
Each arm must attest to that contract and emit all logical generation calls
(including planning/retries) in order, with an explicit role for each call. Count complete rendered
inputs. The judge input digest covers the actual rendered request for that view.

This checks consistency of trusted receipts. It cannot attest to omitted work,
calibrate a judge, measure indexing cost or establish SOTA. Never infer missing
judge hashes from old logs. The unit tests include a minimal receipt example.
"""
import argparse
import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from pathlib import Path

DRAWS = 10_000
SEED = 20261229
PINS = ("dataset_sha256", "reader_sha256", "template_sha256", "judge_sha256",
        "environment_sha256", "rag_sha256", "candidate_sha256")
VIEWS = ("correctness", "full", "cited")


def require(ok, why):
    if not ok:
        raise ValueError(why)


def fields(obj, *keys):
    require(type(obj) is dict and obj.keys() == set(keys), "missing or unexpected fields")


def digest(obj):
    data = json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def check_sha(value):
    require(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), "bad SHA-256")


def positive(n):
    return type(n) is int and n > 0


def validate(contract, expected):
    fields(contract, "schema", "split", "cases", "limits", *PINS)
    require(contract["schema"] == "v8-paired-acceptance/1"
            and contract["split"] in ("development", "holdout"), "unknown protocol")
    require(digest(contract) == expected, "contract drift")
    for name in PINS:
        check_sha(contract[name])
    require(contract["rag_sha256"] != contract["candidate_sha256"], "identical policies")
    limits = contract["limits"]
    fields(limits, "calls", "tokens", "input", "output")
    require(all(map(positive, limits.values())), "invalid shared caps")
    require(type(contract["cases"]) is list, "missing cohort")
    cases = {}
    for row in contract["cases"]:
        fields(row, "case_id", "conversation_id", "abstain")
        for key in ("case_id", "conversation_id"):
            value = row[key]
            require(type(value) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value),
                    "invalid opaque ID")
        require(row["case_id"] not in cases and type(row["abstain"]) is bool,
                "duplicate case or bad refusal label")
        cases[row["case_id"]] = row
    require(any(not c["abstain"] for c in cases.values()), "no answerable cases")
    return cases


def score(row, abstain, judges, answers):
    state, views = row["proposal_status"], row["views"]
    require(state in ("hypothesis", "abstain", "invalid"), "missing or unknown delivery")
    fields(views, *VIEWS)
    readers = [call for call in row["calls"] if call["role"] == "reader"]
    require(readers or state == "invalid", "missing final Reader")
    last = readers[-1] if readers else row["calls"][-1]
    require(state == "invalid" or last["output"] > 0, "empty Reader output")
    identity = (row["case_id"], last["prompt_sha256"], last["response_sha256"])
    votes = {}
    for name in VIEWS:
        view = views[name]
        if state == "invalid" or (state == "abstain" and name != "correctness"):
            require(view is None, "unexpected judge view")
            continue
        fields(view, "input_sha256", "verdict")
        key, vote = view["input_sha256"], view["verdict"]
        check_sha(key)
        require(vote in ("yes", "no", "unresolved"), "unknown verdict")
        require(judges.setdefault(key, vote) == vote, "conflicting verdict for identical input")
        votes[name] = vote
    signature = (state, views, last["input"], last["output"])
    require(answers.setdefault(identity, signature) == signature,
            "inconsistent views or status on identical Reader input and output")
    expected = "abstain" if abstain else "hypothesis"
    strict = state == expected and votes["correctness"] == "yes"
    supported = strict and not abstain and votes["full"] == votes["cited"] == "yes"
    return strict, supported


def read_arm(receipt, expected, policy, limits, cases, judges, answers):
    fields(receipt, "contract_sha256", "policy_sha256", "rows")
    require(receipt["contract_sha256"] == expected and receipt["policy_sha256"] == policy,
            "arm protocol or policy mismatch")
    require(type(receipt["rows"]) is list, "bad ledger")
    scores, usage = {}, Counter()
    for row in receipt["rows"]:
        fields(row, "case_id", "calls", "proposal_status", "views")
        key = row["case_id"]
        require(type(key) is str and key in cases and key not in scores,
                "unexpected or duplicate case")
        require(type(row["calls"]) is list and row["calls"], "missing generation receipt")
        for call in row["calls"]:
            fields(call, "role", "input", "output", "prompt_sha256", "response_sha256")
            require(call["role"] in ("plan", "retrieve", "reader", "review"), "bad role")
            check_sha(call["prompt_sha256"])
            check_sha(call["response_sha256"])
            inp, out = call["input"], call["output"]
            require(positive(inp) and inp <= limits["input"] and type(out) is int
                    and 0 <= out <= limits["output"], "bad call meter or per-call overflow")
            usage.update(calls=1, tokens=inp + out, input=inp, output=out)
            require(usage["calls"] <= limits["calls"] and usage["tokens"] <= limits["tokens"],
                    "arm over budget")
        scores[key] = score(row, cases[key]["abstain"], judges, answers)
    require(scores.keys() == cases.keys(), "incomplete cohort")
    return scores, dict(usage)


def paired(cases, baseline, candidate, index):
    """Resample whole conversations, keeping the estimand question-weighted."""
    groups = defaultdict(list)
    totals = Counter()
    for key, row in sorted(cases.items()):
        if index and row["abstain"]:
            continue
        a, b = baseline[key][index], candidate[key][index]
        groups[row["conversation_id"]].append(b - a)
        totals.update(n=1, rag=int(a), candidate=int(b),
                      repaired=int(b and not a), regressed=int(a and not b))
    clusters = [(sum(g), len(g)) for g in groups.values()]
    ci = None
    if len(clusters) >= 2:
        rng = random.Random(SEED)
        samples = []
        for _ in range(DRAWS):
            diffs, sizes = zip(*rng.choices(clusters, k=len(clusters)), strict=True)
            samples.append(100 * sum(diffs) / sum(sizes))
        samples.sort()
        ci = [samples[DRAWS // 40], samples[-1 - DRAWS // 40]]
    delta = 100 * (totals["repaired"] - totals["regressed"]) / totals["n"]
    return dict(totals, clusters=len(clusters), delta_pp=delta, cluster_ci95_pp=ci)


def evaluate(contract, rag, candidate, *, expected_sha256):
    cases = validate(contract, expected_sha256)
    judges, answers = {}, {}
    args = (contract["limits"], cases, judges, answers)
    a, cost_a = read_arm(rag, expected_sha256, contract["rag_sha256"], *args)
    b, cost_b = read_arm(candidate, expected_sha256, contract["candidate_sha256"], *args)
    require("unresolved" not in judges.values(), "unresolved judge input blocks comparison")
    return dict(contract_sha256=expected_sha256, split=contract["split"], formal_gate=False,
                sota=False, unique_judge_inputs=len(judges), draws=DRAWS, seed=SEED,
                logical_usage=dict(rag=cost_a, candidate=cost_b),
                strict=paired(cases, a, b, 0), supported_correct=paired(cases, a, b, 1))


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("contract", "rag", "candidate"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--contract-sha256", required=True)
    args = parser.parse_args()
    docs = (json.loads(p.read_bytes(), object_pairs_hook=unique)
            for p in (args.contract, args.rag, args.candidate))
    print(json.dumps(evaluate(*docs, expected_sha256=args.contract_sha256), sort_keys=True))


if __name__ == "__main__":
    main()
