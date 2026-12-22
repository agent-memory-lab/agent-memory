"""Development-only alternate Reader on the same labelled full-turn evidence.
No new retrieval policy. Prior Qwen capacity tiers frozen before generation.
Different tokenizer and chat adapter, not an isolated parameter-count ablation.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
from time import perf_counter

from .public_retrieval import DATASET_SHA256, sha, stable
from .v8_bm25_oracle_qa_probe import save, load_sealed, oracle_spans, reader_dependencies
from .v8_oracle_budget_sensitivity import PREVIOUS_FIT, PREVIOUS_OVER

SCHEMA = "v8-oracle-gemma-reader/1"
GOLD_SHA = "232bf21e47b398d68149c44e914582fbacbe181a21eb8f4b46cc042ff3c6e844"
REV = "ce05a90c274239e78711d6d121283ca4f9c1c0c8"
FILE = "google_gemma-3-12b-it-Q4_K_M.gguf"
WEIGHT = "fc57f67efa46d711c346e587cbef7d049e95f3df8db2eb2271153343ef0acc7b"
UPPER = frozenset(("case-0c7faf8580f2908096121e2b", "case-1d065e370f7870bd9baf47f2",
                   "case-2b80b07b185f95cf7d1cf1b0"))
OUTPUT = 48
MAX_CALLS = 41


def cap(key):
    if key in PREVIOUS_FIT:
        return 256
    if key in UPPER:
        return 1024
    if key in PREVIOUS_OVER:
        return 512
    return None


def render(question, date, evidence, instruction):
    data = json.dumps({"q": question, "date": date, "e": evidence},
                      ensure_ascii=False, separators=(",", ":"))
    if re.search(r"<\|[^<>]+\|>|</?think>|<(?:bos|eos|pad|unk|start_of_turn|end_of_turn|start_of_image|end_of_image|image_soft_token)>", data, re.I):
        raise ValueError("reserved control token in prompt")
    return ("<bos><start_of_turn>user\n" + instruction + "\n\n" + data
            + "<end_of_turn>\n<start_of_turn>model\n")


def validate(rows, usage):
    ids = {r["case_id"] for r in rows}
    if len(rows) != MAX_CALLS or ids != PREVIOUS_FIT | PREVIOUS_OVER:
        raise ValueError("fixed diagnostic cohort drift")
    for row in rows:
        n, budget = row["full_input"], cap(row["case_id"])
        if (row["cap"] != budget or row["calls"] not in (0, 1)
                or row["calls"] != int(n is not None and 0 < n <= budget)
                or row["input"] != (n if row["calls"] else 0)
                or not 0 <= row["output"] <= OUTPUT
                or (not row["calls"] and (row["output"] or row["answer"] or row["cited"]))
                or bool(row["answer"]) != (row["status"] == "hypothesis")):
            raise ValueError("invalid alternate Reader receipt")
    for k in ("calls", "input", "output"):
        if sum(r[k] for r in rows) != usage.get(k, 0):
            raise ValueError("meter drift")


def load_reader(root, *, grammar_factory=None):
    import llama_cpp
    if llama_cpp.__version__ != "0.3.23":
        raise ValueError("runtime drift")
    with (root / FILE).open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != WEIGHT:
            raise ValueError("weight drift")
    model = llama_cpp.Llama(model_path=str(root / FILE), n_ctx=1280, n_batch=128,
                            n_ubatch=128, n_threads=4, n_threads_batch=4,
                            n_gpu_layers=0, verbose=False, seed=20261222)
    if model.metadata.get("general.architecture") != "gemma3":
        raise ValueError("architecture drift")
    template = model.metadata.get("tokenizer.chat_template", "")
    if not template or "start_of_turn" not in template or "end_of_turn" not in template:
        raise ValueError("template drift")
    for tag in ("<bos>", "<start_of_turn>", "<end_of_turn>"):
        if len(model.tokenize(tag.encode(), add_bos=False, special=True)) != 1:
            raise ValueError("control tokenization drift")
    usage = Counter()
    def encode(text):
        return model.tokenize(text.encode(), add_bos=False, special=True)
    def predict(text, budget, span_count=None):
        ids = encode(text)
        if not 0 < len(ids) <= budget or usage["calls"] >= MAX_CALLS:
            raise ValueError("reservation exceeded")
        model.reset()
        kwargs = {}
        if grammar_factory is not None:
            if span_count is None:
                raise ValueError("constrained Reader requires explicit span count")
            kwargs["grammar"] = llama_cpp.LlamaGrammar.from_string(grammar_factory(span_count), verbose=False)
        out = model.create_completion(prompt=ids, max_tokens=OUTPUT, temperature=0,
                                      top_p=1.0, seed=20261222, **kwargs)
        met = out["usage"]
        if met["prompt_tokens"] != len(ids) or not 0 <= met["completion_tokens"] <= OUTPUT:
            raise ValueError("receipt drift")
        usage.update(calls=1, input=len(ids), output=met["completion_tokens"])
        return out["choices"][0]["text"], len(ids), met["completion_tokens"]
    return lambda text: len(encode(text)), predict, usage, hashlib.sha256(template.encode()).hexdigest()


def generate(prepared, model, gold_path, gold_sha):
    qa, _, turns = reader_dependencies()
    if gold_sha != GOLD_SHA:
        raise ValueError("historical source projection drift")
    gold = load_sealed(gold_path, gold_sha)
    pins, cases = qa.inputs(prepared)
    if gold["pins"] != pins or set(gold["gold"]) != {q["case_id"] for q,_ in cases}:
        raise ValueError("cohort drift")
    count, predict, usage, template_sha = load_reader(model)
    rows = []
    for q, record in cases:
        key, budget = q["case_id"], cap(q["case_id"])
        if budget is None:
            continue
        source, ids = turns(record), gold["gold"][key]
        spans = oracle_spans(source, ids)
        # Exact same order, dates and complete source strings as Qwen; same instruction.
        evidence = [[i, source[k].occurred_at, source[k].text[a:b]]
                    for i,(k,a,b) in enumerate(spans, 1)]
        qa.packet_text(q["question"], q["question_date"], spans, source)
        n, prompt = None, None
        try:
            prompt = render(q["question"], q["question_date"], evidence, qa.SYSTEM)
            n = count(prompt)
        except ValueError as exc:
            if str(exc) != "reserved control token in prompt":
                raise
        row = dict(case_id=key,cap=budget,full_input=n,calls=0,input=0,output=0,
                   answer="",cited=0,ms=0,status="unsafe" if n is None else "over_budget")
        if n is not None and 0 < n <= budget:
            t = perf_counter()
            text, inp, out = predict(prompt, budget)
            status, answer, refs = qa.parse(text, len(spans))
            if out == OUTPUT:
                status, answer, refs = "limit", "", []
            row.update(calls=1,input=inp,output=out,answer=answer,cited=len(refs),
                       ms=round(1000*(perf_counter()-t),3),status=status)
        rows.append(row)
        print("ALTERNATE_READER_CASE",len(rows),flush=True)
    validate(rows, usage)
    return dict(schema=SCHEMA,formal_gate=False,gold_sha=gold_sha,reader_revision=REV,
                template_sha=template_sha,usage=dict(usage),rows=rows)


def score(pred, pred_sha, data, model, upstream):
    from . import v8_gpt_oss_official_probe as rubric
    from . import v8_gpt_oss_obligation_judge as runner
    if sha(data) != DATASET_SHA256:
        raise ValueError("dataset drift")
    a = load_sealed(pred, pred_sha)
    if (a["schema"] != SCHEMA or a["formal_gate"] is not False
            or a["gold_sha"] != GOLD_SHA or a["reader_revision"] != REV):
        raise ValueError("prediction identity drift")
    validate(a["rows"], a["usage"])
    ids = {r["case_id"] for r in a["rows"]}
    gold = {}
    for raw in json.loads(data.read_text()):
        key = "case-" + stable(raw["question_id"])[:24]
        if key in ids:
            gold[key] = raw
    if set(gold) != ids or any("_abs" in r["question_id"] for r in gold.values()):
        raise ValueError("scoring cohort drift")
    official = rubric.load_prompt(upstream)
    classify, usage = runner.open_classifier(model, MAX_CALLS,
        lambda row,axis: rubric.build_payload(official,row,axis),case_sensitive=False)
    report = []
    for r in a["rows"]:
        raw = gold[r["case_id"]]
        verdict = "not_delivered"
        if r["status"] in ("hypothesis","abstain"):
            value = r["answer"] if r["status"] == "hypothesis" else "ABSTAIN"
            try:
                decision,state = classify((raw["question_type"],raw["question"],raw["answer"],value,False,None),"official")
                verdict = ("correct" if decision else "incorrect") if state == "valid" else "unresolved"
            except ValueError as exc:
                if str(exc) not in ("calibration allowance exceeded","reserved control token"):
                    raise
                verdict = "unresolved"
        report.append({**{k:v for k,v in r.items() if k != "answer"},
                       "category":raw["question_type"],"verdict":verdict})
    bins = {str(b):dict(n=sum(r["cap"] == b for r in report),
                        sent=sum(r["calls"] for r in report if r["cap"] == b),
                        verdicts=dict(Counter(r["verdict"] for r in report if r["cap"] == b)))
            for b in (256,512,1024)}
    return dict(schema=SCHEMA,formal_gate=False,official_benchmark=False,
                scope="label-assisted alternate Reader diagnostic; different tokenizer and template",
                gold_sha=GOLD_SHA,reader_revision=REV,template_sha=a["template_sha"],
                prediction_sha=pred_sha,reader_usage=a["usage"],judge_usage=dict(usage),
                bins=bins,cases=report)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("generate","score"))
    for name in ("prepared","data","model","gold","pred","upstream","output"):
        p.add_argument("--"+name,type=Path)
    p.add_argument("--gold-sha")
    p.add_argument("--pred-sha")
    a = p.parse_args()
    out = (generate(a.prepared,a.model,a.gold,a.gold_sha) if a.command=="generate"
           else score(a.pred,a.pred_sha,a.data,a.model,a.upstream))
    save(a.output,out)
    print("ALTERNATE_READER_SEAL",a.command,sha(a.output),flush=True)


if __name__ == "__main__":
    main()
