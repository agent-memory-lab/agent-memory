"""Blind BM25 Reader-only swap; no oracle or evidence policy changes.

Reuse the exact sealed historical Qwen plan. Same source intervals/order and
256/48 caps. Gemma tokenizer/template may block formerly feasible requests.
Only development cases; local rubric diagnostic, not formal acceptance.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
from time import perf_counter

from .public_retrieval import DATASET_SHA256, sha, stable
from .v8_bm25_oracle_qa_probe import load_sealed, save, reader_dependencies
from .v8_oracle_gemma_reader import render, load_reader, REV

SCHEMA = "v8-blind-gemma-reader/1"
PLAN_SHA = "9ca36b085d32deeab7ba2d40f20bfc1de4f790bd8a67fcce1ad5c1f250ca1bff"
INPUT, OUTPUT, MAX_CALLS = 256, 48, 20


def citation_grammar(span_count):
    """Only transport syntax: no answer or citation inference by the host."""
    if type(span_count) is not int or not 1 <= span_count <= 8:
        raise ValueError("invalid citation scope")
    # Keep abstention available. Range is enforced during decoding; the
    # original parser still rejects duplicates and empty/ABSTAIN answers.
    ids = " | ".join(f'"{i}"' for i in range(1, span_count + 1))
    return ('root ::= "ABSTAIN" | refs ": " answer' + "\n"
            'refs ::= ref ("," ref)*' + "\n"
            'ref ::= ' + ids + "\n"
            r'answer ::= [^ \t\r\n] [^\r\n]*' + "\n")


def read_case(prompt, span_count, count, predict, parse, *, blocked):
    row = dict(baseline_ready=bool(span_count), full_input=None, calls=0,
               input=0, output=0, answer="", cited=0, status=blocked, ms=0)
    if prompt is None:
        return row
    if not span_count:
        raise ValueError("cannot read without frozen evidence")
    n = count(prompt)
    if type(n) is not int or n <= 0:
        raise ValueError("invalid input count")
    row["full_input"] = n
    if n > INPUT:
        row["status"] = "alternate_over_budget"
        return row
    t = perf_counter()
    text, inp, out = predict(prompt, INPUT)
    if inp != n or type(out) is not int or not 0 <= out <= OUTPUT:
        raise ValueError("reader receipt drift")
    status, answer, refs = parse(text, span_count)
    if out == OUTPUT:
        status, answer, refs = "limit", "", []
    row.update(calls=1, input=inp, output=out, answer=answer, cited=len(refs),
               status=status, ms=round(1000*(perf_counter()-t), 3))
    return row


def validate(rows, usage):
    if (len(rows) != 50 or len({r["case_id"] for r in rows}) != 50
            or sum(r["baseline_ready"] for r in rows) != MAX_CALLS):
        raise ValueError("fixed cohort drift")
    for r in rows:
        n = r["full_input"]
        if (type(r["baseline_ready"]) is not bool
                or (n is not None and (type(n) is not int or n <= 0 or not r["baseline_ready"]))
                or r["calls"] not in (0, 1)
                or r["calls"] != int(n is not None and n <= INPUT)
                or r["input"] != (n if r["calls"] else 0)
                or not 0 <= r["output"] <= OUTPUT
                or (not r["calls"] and (r["output"] or r["answer"] or r["cited"]))
                or bool(r["answer"]) != (r["status"] == "hypothesis")):
            raise ValueError("invalid receipt")
    if any(sum(r[k] for r in rows) != usage.get(k, 0) for k in ("calls","input","output")):
        raise ValueError("meter drift")


def generate(prepared, model, plan_path, *, decoder="unconstrained"):
    qa, diag, turns = reader_dependencies()
    p = load_sealed(plan_path, PLAN_SHA)
    pins, cases = qa.inputs(prepared)
    if (p["schema"] != diag.SCHEMA or p["inputs"] != pins
            or p["reader_revision"] != qa.READER_REV or p["packer_sha"] != qa.PACKER_SHA
            or len(p["rows"]) != 50 or len(cases) != 50):
        raise ValueError("plan identity drift")
    if decoder not in ("unconstrained", "citation-grammar/1"):
        raise ValueError("unknown decoder")
    count, predict, usage, template_sha = load_reader(
        model, grammar_factory=citation_grammar if decoder == "citation-grammar/1" else None)
    rows = []
    for (q, record), frozen in zip(cases, p["rows"], strict=True):
        if q["case_id"] != frozen["case_id"] or frozen["ids"] != diag.ids_for(q, record):
            raise ValueError("candidate drift")
        source, spans = turns(record), frozen["spans"]
        if any(k not in frozen["ids"] for k, _, _ in spans):
            raise ValueError("span outside frozen candidate pool")
        prompt, blocked = None, frozen["status"]
        if spans:
            if frozen["status"] != "ready" or not 0 < frozen["input"] <= INPUT:
                raise ValueError("invalid frozen ready plan")
            qa.packet_text(q["question"], q["question_date"], spans, source)
            evidence = [[i, source[k].occurred_at, source[k].text[a:b]]
                        for i, (k, a, b) in enumerate(spans, 1)]
            try:
                prompt = render(q["question"], q["question_date"], evidence, qa.SYSTEM)
            except ValueError as exc:
                if str(exc) != "reserved control token in prompt":
                    raise
                blocked = "alternate_unsafe"
        elif frozen["input"] or frozen["status"] == "ready":
            raise ValueError("invalid frozen blocked plan")
        if prompt is not None and usage["calls"] >= MAX_CALLS:
            raise ValueError("call cap exceeded")
        call = (lambda text, budget: predict(text, budget, len(spans))) if decoder == "citation-grammar/1" else predict
        row = read_case(prompt, len(spans), count, call, qa.parse, blocked=blocked)
        rows.append(dict(case_id=q["case_id"], **row))
        print("BLIND_ALTERNATE_CASE", len(rows), flush=True)
    validate(rows, usage)
    return dict(schema=SCHEMA, formal_gate=False, plan_sha=PLAN_SHA,
                reader_revision=REV, template_sha=template_sha, decoder=decoder, usage=dict(usage), rows=rows)


def score(pred, pred_sha, data, model, upstream, *, decoder="unconstrained"):
    from . import v8_gpt_oss_official_probe as rubric
    from . import v8_gpt_oss_obligation_judge as runner
    if sha(data) != DATASET_SHA256:
        raise ValueError("dataset drift")
    a = load_sealed(pred, pred_sha)
    if (a["schema"] != SCHEMA or a["formal_gate"] is not False
            or a["plan_sha"] != PLAN_SHA or a["reader_revision"] != REV
            or decoder not in ("unconstrained", "citation-grammar/1")
            or a.get("decoder", "unconstrained") != decoder):
        raise ValueError("prediction identity drift")
    validate(a["rows"], a["usage"])
    ids = {r["case_id"] for r in a["rows"]}
    gold = {}
    for raw in json.loads(data.read_text()):
        key = "case-" + stable(raw["question_id"])[:24]
        if key in ids:
            gold[key] = raw
    if set(gold) != ids or sum("_abs" in r["question_id"] for r in gold.values()) != 6:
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
                decision,state = classify((raw["question_type"],raw["question"],raw["answer"],
                                           value,abstain,None),"official")
                verdict = ("correct" if decision else "incorrect") if state == "valid" else "unresolved"
            except ValueError as exc:
                if str(exc) not in ("calibration allowance exceeded","reserved control token"):
                    raise
                verdict = "unresolved"
        report.append({**{k:v for k,v in r.items() if k != "answer"},
                       "category":raw["question_type"],"abstain":abstain,"verdict":verdict})
    return dict(schema=SCHEMA, formal_gate=False, official_benchmark=False,
                scope="blind fixed-plan BM25 Reader swap; different tokenizer and template",
                plan_sha=PLAN_SHA, reader_revision=REV, template_sha=a["template_sha"], decoder=decoder,
                prediction_sha=pred_sha, reader_usage=a["usage"], judge_usage=dict(usage),
                verdicts=dict(Counter(r["verdict"] for r in report)), cases=report)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("generate","score"))
    for name in ("prepared","data","model","plan","pred","upstream","output"):
        p.add_argument("--"+name,type=Path)
    p.add_argument("--pred-sha")
    p.add_argument("--decoder", choices=("unconstrained", "citation-grammar/1"), default="unconstrained")
    a = p.parse_args()
    out = (generate(a.prepared,a.model,a.plan,decoder=a.decoder) if a.command=="generate"
           else score(a.pred,a.pred_sha,a.data,a.model,a.upstream,decoder=a.decoder))
    save(a.output,out)
    print("BLIND_ALTERNATE_SEAL",a.command,sha(a.output),flush=True)


if __name__ == "__main__":
    main()
