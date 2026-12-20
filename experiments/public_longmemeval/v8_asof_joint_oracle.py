"""Scorer-only whole-turn feasibility on the actual as-of dual Reader pool.

The bounded exhaustive search freezes subset costs without answer labels.
It measures full annotated turns, not answer entailment or excerpt feasibility.
No model weights, generation, API, or production dispatch.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
from time import perf_counter

from . import development_retrieval as dev
from . import v8_asof_reader_capacity as base
from . import v8_asof_quote_packing as quote
from .public_retrieval import DATASET_SHA256, sha, stable

SCHEMA = "v8-asof-joint-whole-turn-oracle/1"
CLOSURE_SHA = "39466d453e21891b67d4064795a456b4a9f0d17ee03fc140e575ac06441beb7e"
MAX_POOL = 10
BUDGETS = (256, 512)


def freeze_pool(row, arm, sources, ranking, pool, encoders):
    if (len(ranking) != len(set(ranking)) or len(pool) != len(set(pool))
            or not set(pool) <= set(ranking) <= sources.keys()
            or set(encoders) != set(base.MODELS)):
        raise ValueError("invalid frozen pool")
    keys = [k for k in ranking if k in set(pool)]
    searched = keys[:MAX_POOL]
    costs = []
    start = perf_counter()
    for mask in range(1 << len(searched)):
        items = [k for i, k in enumerate(searched) if mask & (1 << i)]
        plan = dict(spans=[[k, 0, len(sources[k][1])] for k in items],
                    pieces=[list(sources[k]) for k in items])
        prompt = base.render(dict(row, arms={arm: plan}), arm)
        ns = [encoders[name](prompt)[1] for name in base.MODELS]
        if any(type(n) is not int or n <= 0 for n in ns):
            raise ValueError("invalid count")
        costs.append(ns)
    return dict(pool=[[k, len(sources[k][1])] for k in keys],
                searched=searched, exhaustive=len(searched) == len(keys),
                costs=costs, elapsed_ms=round((perf_counter()-start)*1000, 3))


def classify(trace, selected, gold, unavailable, budget):
    pool = dict(trace["pool"])
    keys = trace["searched"]
    costs = trace["costs"]
    if (len(pool) != len(trace["pool"]) or keys != list(pool)[:MAX_POOL]
            or trace["exhaustive"] != (len(keys) == len(pool))
            or len(costs) != 1 << len(keys)
            or any(len(ns) != len(base.MODELS) or
                   any(type(n) is not int or n <= 0 for n in ns) for ns in costs)
            or any(k not in pool or not 0 <= a < b <= pool[k] for k, a, b in selected)):
        raise ValueError("invalid frozen trace")
    if not gold:
        return dict(category="abstention", gold_turns=0, full=0, all_touched=0,
                    feasible_witness=False, complete=False)
    for k in set(pool) & set(gold):
        a,b = gold[k]
        if not 0 <= a < b <= pool[k]:
            raise ValueError("label coordinate drift")
    full, complete = base.coverage(selected, gold)
    touched = sum(any(k == key and i < b and j > a for k,i,j in selected)
                  for key,(a,b) in gold.items())
    target = set(gold)
    missing = target - set(pool)
    mask_gold = sum(1 << i for i,k in enumerate(keys) if k in target)
    best = None
    if target <= set(keys):
        # Enumerate supersets too: exact tokenizer cost need not be monotone.
        for mask, ns in enumerate(costs):
            if mask & mask_gold == mask_gold:
                value = max(ns)
                best = value if best is None else min(best, value)
    witness = best is not None and best <= budget
    if target & set(unavailable):
        kind = "time_invisible"
    elif missing:
        kind = "candidate_missing"
    elif complete:
        kind = "selected_complete"
    elif witness:
        kind = "whole_turn_feasible_not_selected"
    elif trace["exhaustive"]:
        kind = "whole_turn_infeasible"
    else:
        kind = "search_limited_unknown"
    return dict(category=kind, gold_turns=len(gold), full=full,
                all_touched=int(touched == len(gold)), complete=bool(complete),
                available_turns=len(target & set(pool)),
                feasible_witness=witness, min_observed_joint_tokens=best,
                exhaustive=trace["exhaustive"])


def freeze(root):
    from transformers import AutoTokenizer
    original = root / "reader-inputs.json"
    shared = root / "reader-inputs-shared.json"
    past = root / "past.json"
    if sha(past) != base.PAST or sha(shared) != CLOSURE_SHA:
        raise ValueError("frozen control drift")
    payload = json.loads(original.read_bytes())
    closed = json.loads(shared.read_bytes())
    old = json.loads(past.read_bytes())
    selected, digest = dev.pinned_inputs(root / "prepared")
    if (payload["prepared_manifest"] != digest or payload["dataset"] != DATASET_SHA256
            or closed["original_input_sha"] != sha(original)
            or old["control"] != base.CONTROL):
        raise ValueError("source drift")
    queries = dev.read_selected(root / "prepared/queries.jsonl", selected)
    corpora = dev.read_selected(root / "prepared/corpus.jsonl", selected)
    encoders, tokenizers = {}, {}
    for name, (_, rev) in base.MODELS.items():
        folder = root / name
        if (folder / "revision").read_text().strip() != rev:
            raise ValueError("tokenizer revision drift")
        tok = AutoTokenizer.from_pretrained(folder, local_files_only=True, trust_remote_code=False)
        encoders[name] = base.encoder_for(tok, name)
        tokenizers[name] = dict(revision=rev, files={p.name: sha(p) for p in sorted(folder.iterdir()) if p.is_file()})
    rows = []
    for row, prior, trial in zip(payload["rows"], old["rows"], closed["rows"], strict=True):
        cid = row["case_id"]
        if row != base.frozen_arms(queries[cid], corpora[cid], prior) or trial["case_id"] != cid:
            raise ValueError("input drift")
        sources, excluded = base.visible_sources(queries[cid], corpora[cid])
        arms = {}
        for arm in ("bm25", "role"):
            p = prior["arms"][arm]
            q = trial["arms"][arm]
            actual = {name: enc(base.render(trial, arm))[1] for name,enc in encoders.items()}
            if actual != q["counts"] or (q["spans"] and max(actual.values()) > base.CAP):
                raise ValueError("closure token drift")
            arms[arm] = dict(trace=freeze_pool(row, arm, sources, p["ranking"], p["pool"], encoders),
                             selected=q["spans"])
        rows.append(dict(case_id=cid, unavailable=sorted(excluded), arms=arms))
    if [r["case_id"] for r in rows] != sorted(selected) or len(rows) != 50:
        raise ValueError("cohort drift")
    dev.write_new(root/"joint-oracle.json", dict(schema=SCHEMA, control=base.PAST,
                  dataset=DATASET_SHA256, closure_sha=CLOSURE_SHA, tokenizers=tokenizers,
                  model_calls=0, rows=rows))


def score(root, data, expected):
    trace = root/"joint-oracle.json"
    if sha(trace) != expected or sha(data) != DATASET_SHA256:
        raise ValueError("score identity drift")
    frozen = json.loads(trace.read_bytes())
    ids = json.loads((Path(__file__).parent/"protocol/development.case-ids.json").read_bytes())
    if (frozen["schema"] != SCHEMA or frozen["control"] != base.PAST
            or frozen["closure_sha"] != CLOSURE_SHA or frozen["model_calls"] != 0
            or len(ids) != 50 or len(set(ids)) != 50
            or [r["case_id"] for r in frozen["rows"]] != sorted(ids)):
        raise ValueError("trace cohort drift")
    truth = {key: r for r in json.loads(data.read_bytes())
             if (key := "case-"+stable(r["question_id"])[:24]) in ids}
    if set(truth) != set(ids):
        raise ValueError("reference cohort drift")
    totals, results = {}, []
    for row in frozen["rows"]:
        raw = truth[row["case_id"]]
        gold = {} if "_abs" in raw["question_id"] else base.label_spans(raw)
        arms = {}
        for arm,p in row["arms"].items():
            for budget in BUDGETS:
                name = arm+"_"+str(budget)
                m = classify(p["trace"], p["selected"], gold, row["unavailable"], budget)
                totals.setdefault(name, Counter())[m["category"]] += 1
                arms[name] = m
        results.append(dict(case_id=row["case_id"], category=raw["question_type"], arms=arms))
    print("ORACLE_SUMMARY", json.dumps(dict(trace_sha256=expected, totals=totals,
          model_calls=0, answer_accuracy=None, semantic_sufficiency=None), sort_keys=True))
    for row in results:
        print("ORACLE_CASE", json.dumps(row, sort_keys=True))


def self_test():
    trace = dict(pool=[["a", 9], ["b", 9]], searched=["a","b"], exhaustive=True,
                 costs=[[10,11],[260,250],[11,12],[200,201]])
    assert classify(trace, [], {"a":(2,9)}, [], 256)["category"] == "whole_turn_feasible_not_selected"
    assert classify(trace, [], {"a":(2,9)}, ["a"], 256)["category"] == "time_invisible"
    assert classify(trace, [], {"c":(2,9)}, [], 256)["category"] == "candidate_missing"
    assert classify(trace, [["a",2,9]], {"a":(2,9)}, [], 256)["category"] == "selected_complete"
    assert classify(trace, [], {"a":(2,9)}, [], 128)["category"] == "whole_turn_infeasible"
    large = dict(pool=[[str(i),9] for i in range(11)], searched=[str(i) for i in range(10)],
                 exhaustive=False, costs=[[100,100]]*1024)
    assert classify(large, [], {"10":(2,9)}, [], 256)["category"] == "search_limited_unknown"


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage", choices=("self-test","freeze","score"))
    p.add_argument("root", type=Path, nargs="?")
    p.add_argument("--data", type=Path)
    p.add_argument("--digest")
    a = p.parse_args()
    if a.stage == "self-test":
        self_test()
    elif a.stage == "freeze":
        freeze(a.root)
    else:
        score(a.root, a.data, a.digest)
