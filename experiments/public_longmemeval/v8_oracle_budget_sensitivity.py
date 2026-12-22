"""Label-assisted budget sensitivity, development diagnostic ONLY.

Same Qwen weights, chat rendering and full labelled turns as run 50995943235.
Do not rerun its 11 already feasible prompts; generate only previously blocked
prompts that fit the diagnostic 1024-token limit. Never a production strategy,
never a 256-token acceptance score. No raw text or predictions in public logs.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from time import perf_counter

from .public_retrieval import DATASET_SHA256, sha, stable
from .v8_bm25_oracle_qa_probe import save, load_sealed, oracle_spans, reader_dependencies

SCHEMA = "v8-oracle-budget-sensitivity/1"
LIMIT, OUTPUT, MAX_CALLS = 1024, 48, 30
PREVIOUS_FIT = frozenset(["case-00aebf44ad9f1885855dc145","case-07a4892765aa8d20c7a49db7","case-091dc5bd3e3ee174c2e85b6c","case-0949e33e06133d488693090c","case-0960fd2d512c9e1a6fbb3b87","case-0ecc7f01309adf8093feb5ea","case-10794aacf13055e6ff9813f5","case-1617a92133315f78b527efdb","case-1f8d236454957a7c0fb553fa","case-22e829d10627091ccafad61b","case-4082a1f9395ed87024d47a80"])
PREVIOUS_OVER = frozenset(["case-004dd3108f56f34bd0e0ea8a","case-014fb4c97ff8e15ec1caa0bd","case-020e09f40baf75df4fca348e","case-02691a50f0349f229573cab8","case-034ada270915a3641cb4dd67","case-03a285ddd52c7e809f1dfe15","case-04b4e918009711ecb05852cc","case-0674065b09b234e772f18720","case-071f08c3b4eaa3fff9422d1d","case-07961597aa150a81e7f5042c","case-08a6fce266adcbdf56c9bf9e","case-0a277fc8e261199ab07d0574","case-0aed665e45eadf4a3abe3cec","case-0c1056c7c4abd9ad811efac7","case-0c7faf8580f2908096121e2b","case-0cafe522c2aca60517bece0c","case-0d03f8a5e6f40550a344546c","case-0f520805c8ff03f7220ac08b","case-0f9ce5f4aa8b01f84e8eeb05","case-0fddb9ec809f125f04beaf7f","case-11690e6c8e5b622baece40c9","case-117d330ee99d54af3b6b9b8c","case-132ba351d5af310aadc51909","case-1575e047ecf36ecdbe919266","case-1643f5516476d0ed7bfd1010","case-1ae88bbc10f07fcc7fafe49f","case-1c38f676bd648a1a7be5ff07","case-1d065e370f7870bd9baf47f2","case-2671d305af4d70e6d01ed7e0","case-2b80b07b185f95cf7d1cf1b0"])


def classify_capacity(n):
    if n is None:
        return "unavailable"
    if type(n) is not int or n <= 0:
        raise ValueError("invalid input count")
    if n <= 256:
        return "previous_fit"
    if n <= 512:
        return "fit512"
    if n <= LIMIT:
        return "fit1024"
    return "over1024"


def project(prepared, data):
    if sha(data) != DATASET_SHA256:
        raise ValueError("dataset digest drift")
    qa, _, _ = reader_dependencies()
    pins, cases = qa.inputs(prepared)
    selected = {q["case_id"] for q, _ in cases}
    result = {}
    for raw in json.loads(data.read_text()):
        key = "case-" + stable(raw["question_id"])[:24]
        if key not in selected:
            continue
        required, unusable = qa.labelled_turn_ids(raw)
        result[key] = sorted(required) if required and not unusable and "_abs" not in raw["question_id"] else []
    if len(selected) != 50 or set(result) != selected:
        raise ValueError("development cohort drift")
    return dict(schema=SCHEMA, pins=pins, gold=result)


def load_reader(root):
    import llama_cpp
    qa, _, _ = reader_dependencies()
    if llama_cpp.__version__ != "0.3.23" or (root / "revision").read_text().strip() != qa.READER_REV:
        raise ValueError("runtime/revision drift")
    with (root / qa.MODEL_FILE).open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != qa.WEIGHT:
            raise ValueError("weights drift")
    model = llama_cpp.Llama(model_path=str(root / qa.MODEL_FILE), n_ctx=1280, n_batch=128,
                            n_ubatch=128, n_threads=4, n_threads_batch=4,
                            n_gpu_layers=0, verbose=False, seed=20261222)
    if (model.metadata.get("general.architecture") != "qwen35"
            or hashlib.sha256(model.metadata.get("tokenizer.chat_template", "").encode()).hexdigest() != qa.TEMPLATE):
        raise ValueError("template drift")
    usage = Counter()
    def encode(text):
        return model.tokenize(text.encode(), add_bos=False, special=True)
    def predict(text):
        ids = encode(text)
        if not 256 < len(ids) <= LIMIT or usage["calls"] >= MAX_CALLS:
            raise ValueError("diagnostic reservation exceeded")
        model.reset()
        out = model.create_completion(prompt=ids, max_tokens=OUTPUT, temperature=0,
                                      top_p=1.0, seed=20261222)
        met = out["usage"]
        if met["prompt_tokens"] != len(ids) or not 0 <= met["completion_tokens"] <= OUTPUT:
            raise ValueError("receipt drift")
        usage.update(calls=1, input=len(ids), output=met["completion_tokens"])
        return out["choices"][0]["text"], len(ids), met["completion_tokens"]
    return lambda text: len(encode(text)), predict, usage


def validate(rows, usage):
    if len(rows) != 50 or len({r["case_id"] for r in rows}) != 50:
        raise ValueError("cohort drift")
    if {r["case_id"] for r in rows if r["capacity"] == "previous_fit"} != PREVIOUS_FIT:
        raise ValueError("previous fit cohort drift")
    if {r["case_id"] for r in rows if r["capacity"] in ("fit512","fit1024","over1024")} != PREVIOUS_OVER:
        raise ValueError("previous blocked cohort drift")
    for r in rows:
        eligible = r["capacity"] in ("fit512","fit1024")
        if (classify_capacity(r["full_input"]) != r["capacity"]
                or r["calls"] != int(eligible)
                or r["input"] != (r["full_input"] if eligible else 0)
                or not 0 <= r["output"] <= OUTPUT
                or (not eligible and (r["output"] or r["answer"] or r["cited"]))
                or bool(r["answer"]) != (r["status"] == "hypothesis")):
            raise ValueError("invalid prediction receipt")
    if any(sum(r[k] for r in rows) != usage.get(k,0) for k in ("calls","input","output")):
        raise ValueError("meter drift")


def generate(prepared, model, gold_path, gold_sha):
    qa, _, turns = reader_dependencies()
    gold = load_sealed(gold_path, gold_sha)
    pins, cases = qa.inputs(prepared)
    if gold["schema"] != SCHEMA or gold["pins"] != pins or set(gold["gold"]) != {q["case_id"] for q,_ in cases}:
        raise ValueError("projection drift")
    count, predict, usage = load_reader(model)
    plans = []
    for q, rec in cases:
        key = q["case_id"]
        source, ids = turns(rec), gold["gold"][key]
        prompt, spans = None, []
        if ids and set(ids) <= set(source):
            spans = oracle_spans(source, ids)
            try:
                prompt = qa.packet_text(q["question"], q["question_date"], spans, source)
            except ValueError as exc:
                if str(exc) != "reserved control token in prompt":
                    raise
        n = count(prompt) if prompt is not None else None
        plans.append((key, prompt, spans, n, classify_capacity(n)))
    # Prove the exact prior classification before spending generation budget.
    if ({k for k,_,_,_,c in plans if c == "previous_fit"} != PREVIOUS_FIT
            or {k for k,_,_,_,c in plans if c in ("fit512","fit1024","over1024")} != PREVIOUS_OVER):
        raise ValueError("previous oracle capacity cohort drift")
    rows = []
    for key,prompt,spans,n,capacity in plans:
        row = dict(case_id=key, full_input=n, capacity=capacity, calls=0, input=0,
                   output=0, answer="", cited=0, ms=0, status=capacity)
        if capacity in ("fit512","fit1024"):
            start = perf_counter()
            text, inp, out = predict(prompt)
            status, answer, refs = qa.parse(text, len(spans))
            if out == OUTPUT:
                status, answer, refs = "limit", "", []
            row.update(calls=1,input=inp,output=out,answer=answer,cited=len(refs),
                       ms=round(1000*(perf_counter()-start),3),status=status)
        rows.append(row)
        print("ORACLE_BUDGET_CASE",len(rows),flush=True)
    validate(rows, usage)
    return dict(schema=SCHEMA, formal_gate=False, gold_sha=gold_sha, usage=dict(usage), rows=rows)


def score(pred, pred_sha, data, model, upstream):
    from . import v8_gpt_oss_official_probe as rubric
    from . import v8_gpt_oss_obligation_judge as runner
    if sha(data) != DATASET_SHA256:
        raise ValueError("dataset digest drift")
    a = load_sealed(pred, pred_sha)
    if a["schema"] != SCHEMA or a["formal_gate"] is not False:
        raise ValueError("prediction identity drift")
    validate(a["rows"], a["usage"])
    ids = {r["case_id"] for r in a["rows"]}
    gold = {}
    for raw in json.loads(data.read_text()):
        key = "case-" + stable(raw["question_id"])[:24]
        if key in ids:
            gold[key] = raw
    if set(gold) != ids:
        raise ValueError("scoring cohort drift")
    official = rubric.load_prompt(upstream)
    classify, usage = runner.open_classifier(model, MAX_CALLS,
        lambda row,axis: rubric.build_payload(official,row,axis),case_sensitive=False)
    report = []
    for r in a["rows"]:
        raw = gold[r["case_id"]]
        abstain = "_abs" in raw["question_id"]
        verdict = "not_delivered"
        if r["status"] in ("hypothesis","abstain"):
            value = r["answer"] if r["status"] == "hypothesis" else "ABSTAIN"
            try:
                decision,state = classify((raw["question_type"],raw["question"],raw["answer"],value,abstain,None),"official")
                verdict = ("correct" if decision else "incorrect") if state == "valid" else "unresolved"
            except ValueError as exc:
                if str(exc) not in ("calibration allowance exceeded","reserved control token"):
                    raise
                verdict = "unresolved"
        report.append({**{k:v for k,v in r.items() if k != "answer"},
                       "category":raw["question_type"],"abstain":abstain,"verdict":verdict})
    bins = {}
    for key in ("previous_fit","fit512","fit1024","over1024","unavailable"):
        rows = [r for r in report if r["capacity"] == key]
        bins[key] = dict(n=len(rows),sent=sum(r["calls"] for r in rows),
                         verdicts=dict(Counter(r["verdict"] for r in rows)))
    return dict(schema=SCHEMA, formal_gate=False, official_benchmark=False,
                scope="label-assisted capacity sensitivity only; not 256-token QA",
                reader_revision="1379f25c6b505a3fc737bd7818cb09389cf807c1",
                prediction_sha=pred_sha,reader_usage=a["usage"],judge_usage=dict(usage),
                bins=bins,cases=report)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("project","generate","score"))
    for name in ("prepared","data","model","gold","pred","upstream","output"):
        p.add_argument("--"+name,type=Path)
    p.add_argument("--gold-sha")
    p.add_argument("--pred-sha")
    a = p.parse_args()
    if a.command == "project":
        out = project(a.prepared,a.data)
    elif a.command == "generate":
        out = generate(a.prepared,a.model,a.gold,a.gold_sha)
    else:
        out = score(a.pred,a.pred_sha,a.data,a.model,a.upstream)
    save(a.output,out)
    print("BUDGET_DIAGNOSTIC_SEAL",a.command,sha(a.output),flush=True)


if __name__ == "__main__":
    main()
