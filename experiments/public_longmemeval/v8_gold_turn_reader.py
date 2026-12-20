"""Development-only gold-turn Reader diagnostic, NOT a retrieval policy.

Gold turn coordinates construct the oracle. Reference answers are not inserted
in Reader prompts. No raw text or predictions are exported. 512 is diagnostic
only; literal hits are not semantic accuracy.
"""
import argparse
from collections import Counter
import json
from pathlib import Path

from . import development_retrieval as dev
from . import v8_asof_reader_capacity as base
from .public_retrieval import DATASET_SHA256, sha, stable

SCHEMA = "v8-gold-turn-reader-diagnostic/1"
BUDGETS = (256, 512)


def references(data, ids):
    if sha(data) != DATASET_SHA256:
        raise ValueError("dataset drift")
    rows = {k: r for r in json.loads(data.read_bytes())
            if (k := "case-"+stable(r["question_id"])[:24]) in ids}
    if set(rows) != set(ids) or len(ids) != 50:
        raise ValueError("development cohort drift")
    return rows


def plan(query, sources, excluded, gold, encoders):
    if not gold:
        return dict(reason="abstention_not_oracle_tested", cap=None)
    if set(gold) & set(excluded):
        return dict(reason="time_invisible", cap=None)
    if not set(gold) <= sources.keys():
        raise ValueError("gold coordinate missing")
    for k, (a, b) in gold.items():
        if not 0 <= a < b <= len(sources[k][1]):
            raise ValueError("gold coordinate drift")
    keys = sorted(gold, key=lambda k: (base.instant(sources[k][0]), k))
    row = dict(query, arms={"gold": dict(
        spans=[[k,0,len(sources[k][1])] for k in keys],
        pieces=[list(sources[k]) for k in keys])})
    counts = {name: fn(base.render(row, "gold"))[1] for name, fn in encoders.items()}
    if set(counts) != set(base.MODELS) or any(type(n) is not int or n <= 0 for n in counts.values()):
        raise ValueError("invalid counts")
    cap = next((b for b in BUDGETS if max(counts.values()) <= b), None)
    if cap is None:
        return dict(reason="gold_only_over_512", cap=None, counts=counts)
    return dict(reason="eligible", cap=cap, counts=counts, row=row)


def freeze(root, data):
    from transformers import AutoTokenizer
    ids, manifest = dev.pinned_inputs(root/"prepared")
    truth = references(data, ids)
    queries = dev.read_selected(root/"prepared/queries.jsonl", ids)
    corpora = dev.read_selected(root/"prepared/corpus.jsonl", ids)
    encoders = {}
    for name, (_, rev) in base.MODELS.items():
        folder = root/name
        if (folder/"revision").read_text().strip() != rev:
            raise ValueError("tokenizer revision drift")
        tok = AutoTokenizer.from_pretrained(folder, local_files_only=True, trust_remote_code=False)
        encoders[name] = base.encoder_for(tok, name)
    rows = []
    for cid in sorted(ids):
        raw = truth[cid]
        gold = {} if "_abs" in raw["question_id"] else base.label_spans(raw)
        if not gold and "_abs" not in raw["question_id"]:
            raise ValueError("missing answer-bearing annotation")
        sources, excluded = base.visible_sources(queries[cid], corpora[cid])
        rows.append(dict(case_id=cid, **plan(queries[cid], sources, excluded, gold, encoders)))
    dev.write_new(root/"gold-reader-input.json", dict(schema=SCHEMA, dataset=DATASET_SHA256,
                  prepared_manifest=manifest, rows=rows))
    print("GOLD_PLAN", json.dumps(Counter(r["reason"] if r["cap"] is None else str(r["cap"])
                                          for r in rows), sort_keys=True))


def run(root, name, expected):
    path = root/"gold-reader-input.json"
    if sha(path) != expected:
        raise ValueError("oracle input drift")
    p = json.loads(path.read_bytes())
    if p["schema"] != SCHEMA or p["dataset"] != DATASET_SHA256 or len(p["rows"]) != 50:
        raise ValueError("oracle identity drift")
    encode, generate, model = base.load_model(name, root/name)
    rows = []
    for r in p["rows"]:
        rec = dict(case_id=r["case_id"], cap=r["cap"], reason=r["reason"])
        if r["cap"] is not None:
            obs = base.observe(base.render(r["row"], "gold"), encode, generate, r["cap"])
            if obs["calls"] != 1 or obs["input"] != r["counts"][name]:
                raise ValueError("oracle Reader input drift")
            rec["observation"] = obs
        rows.append(rec)
        if len(rows) % 10 == 0:
            print("completed", name, len(rows), flush=True)
    dev.write_new(root/f"gold-{name}.json", dict(schema=SCHEMA, input_sha=expected,
                  model=model, rows=rows))


def score(root, data, expected, flan_sha, qwen_sha):
    ids = json.loads((Path(__file__).parent/"protocol/development.case-ids.json").read_bytes())
    truth = references(data, ids)
    traces = {}
    for name, digest in (("flan", flan_sha), ("qwen", qwen_sha)):
        f = root/f"gold-{name}.json"
        if sha(f) != digest:
            raise ValueError("trace digest drift")
        p = json.loads(f.read_bytes())
        if (p["schema"] != SCHEMA or p["input_sha"] != expected
                or p["model"]["revision"] != base.MODELS[name][1]
                or [r["case_id"] for r in p["rows"]] != sorted(ids)):
            raise ValueError("trace identity drift")
        traces[name] = p["rows"]
    totals, rows = {}, []
    for f, q in zip(traces["flan"], traces["qwen"], strict=True):
        if (f["case_id"],f["reason"],f["cap"]) != (q["case_id"],q["reason"],q["cap"]):
            raise ValueError("paired cohort drift")
        cid = f["case_id"]
        raw = truth[cid]
        ref, kind = base.reference_literal(raw["answer"])
        row = dict(case_id=cid, category=raw["question_type"], cap=f["cap"],
                   reason=f["reason"], arms={})
        for name, r in (("flan",f),("qwen",q)):
            if r["cap"] is None:
                continue
            o = r["observation"]
            if o["calls"] != 1 or not 0 < o["input"] <= r["cap"] or not 0 < o["output"] <= base.OUTPUT:
                raise ValueError("invalid oracle receipt")
            hit = None if ref is None else int(o["literal"] == ref)
            arm = dict(literal_hit=hit, reference_kind=kind, status=o["status"],
                       input=o["input"], output=o["output"], ms=o["ms"])
            row["arms"][name] = arm
            t = totals.setdefault(name+"/"+str(r["cap"]), Counter())
            t["calls"] += 1
            t["comparable"] += int(hit is not None)
            t["literal_hits"] += hit or 0
            t["input"] += o["input"]
            t["output"] += o["output"]
            t["abstain"] += int(o["status"] == "abstain")
        rows.append(row)
    paired = {str(b):base.paired([r["arms"]["qwen"]["literal_hit"]-r["arms"]["flan"]["literal_hit"]
                                  for r in rows if r["cap"] == b and
                                  all(a["literal_hit"] is not None for a in r["arms"].values())])
              for b in BUDGETS}
    summary = dict(schema=SCHEMA, input_sha=expected, totals=totals, paired=paired,
                   answer_accuracy=None, semantic_sufficiency=None, rows=rows)
    dev.write_new(root/"gold-reader-score.json", summary)
    print("GOLD_SUMMARY",json.dumps({k:v for k,v in summary.items() if k != "rows"},sort_keys=True))
    for row in rows:
        print("GOLD_CASE",json.dumps(row,sort_keys=True))


def self_test():
    when = "2026-01-01T00:00:00+00:00"
    query = dict(case_id="x", question="city?", question_date=when)
    sources = {"a":(when,"user: Lyon"), "b":(when,"user: Paris")}
    gold = {"a":(6,10)}
    enc = {k:lambda p: (None, 200) for k in base.MODELS}
    assert plan(query,sources,[],gold,enc)["cap"] == 256
    assert plan(query,sources,["a"],gold,enc)["reason"] == "time_invisible"
    assert plan(query,sources,[],{},enc)["cap"] is None
    enc = {k:lambda p: (None, 300) for k in base.MODELS}
    p = plan(query,sources,[],gold,enc)
    assert p["cap"] == 512 and "Paris" not in base.render(p["row"],"gold")
    enc = {k:lambda p: (None, 513) for k in base.MODELS}
    assert plan(query,sources,[],gold,enc)["reason"] == "gold_only_over_512"


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage",choices=("self-test","freeze","run","score"))
    p.add_argument("root",type=Path,nargs="?")
    p.add_argument("--data",type=Path)
    p.add_argument("--model",choices=base.MODELS)
    p.add_argument("--digest")
    p.add_argument("--flan-sha")
    p.add_argument("--qwen-sha")
    a = p.parse_args()
    if a.stage == "self-test":
        self_test()
    elif a.stage == "freeze":
        freeze(a.root,a.data)
    elif a.stage == "run":
        run(a.root,a.model,a.digest)
    else:
        score(a.root,a.data,a.digest,a.flan_sha,a.qwen_sha)
