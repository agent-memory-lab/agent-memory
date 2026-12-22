"""Development-only BM25 QA and labelled-evidence Reader diagnostic.

The blind baseline is sealed before reading any evaluator labels. The oracle
is a separate, label-assisted diagnostic, never a retrieval policy or a
benchmark score. Both use the same pinned Qwen reader and full 256/48 caps.
Only anonymized local-rubric diagnostics leave the runner; formal_gate=False.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
from time import perf_counter

from .public_retrieval import DATASET_SHA256, sha, stable

INPUT, OUTPUT = 256, 48
EXPECTED_PROJECTION = "334b745819dc4e6d34593e805a005927cba7cfeba97652f85ab1b7b6a7cfd561"


def reader_dependencies():
    from . import v8_native_e5_causal_qa as qa
    from . import v8_bm25_packing_diagnostic as diag
    from .v8_reader_delivery import turns
    return qa, diag, turns

SCHEMA = "v8-bm25-oracle-qa-probe/1"


def load_sealed(path, digest):
    if not digest or sha(path) != digest:
        raise ValueError("private artifact digest drift")
    return json.loads(path.read_text())


def save(path, value):
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, sort_keys=True, allow_nan=False)
        f.write("\n")


def oracle_spans(source, ids):
    if not ids or len(ids) != len(set(ids)) or not set(ids) <= set(source):
        raise ValueError("invalid diagnostic label set")
    return [[k, 0, len(source[k].text)] for k in
            sorted(ids, key=lambda k: (source[k].occurred_at, k))]


def read_one(prompt, spans, count, predict, *, blocked):
    if prompt is None:
        return dict(status=blocked, calls=0, input=0, output=0, answer="",
                    cited=[], ms=0)
    start = perf_counter()
    n = count(prompt)
    if not 0 < n <= INPUT:
        return read_one(None, [], count, predict, blocked="over_budget")
    text, inp, out = predict(prompt)
    if inp != n or not 0 <= out <= OUTPUT:
        raise ValueError("reader receipt mismatch")
    qa, _, _ = reader_dependencies()
    status, answer, refs = qa.parse(text, len(spans))
    # A completion exactly at the cap is not presumed complete.
    if out == OUTPUT:
        status, answer, refs = "limit", "", []
    return dict(status=status, calls=1, input=inp, output=out, answer=answer,
                cited=[spans[i-1] for i in refs],
                ms=round(1000*(perf_counter()-start), 3))


def validate_meter(rows, usage):
    for k in ("calls", "input", "output"):
        if sum(r[k] for r in rows) != usage.get(k, 0):
            raise ValueError("meter mismatch")
    if len(rows) != 50 or len({r["case_id"] for r in rows}) != 50:
        raise ValueError("cohort drift")
    for r in rows:
        if (r["calls"] not in (0,1) or bool(r["calls"]) != bool(r["input"])
                or not 0 <= r["input"] <= INPUT
                or not 0 <= r["output"] <= OUTPUT
                or (not r["calls"] and r["output"])
                or bool(r["answer"]) != (r["status"] == "hypothesis")
                or (not r["calls"] and (r["answer"] or r["cited"]))):
            raise ValueError("invalid frozen prediction")


def baseline(prepared, model, plan_path, plan_sha):
    qa, diag, turns = reader_dependencies()
    plan = load_sealed(plan_path, plan_sha)
    pins, cases = qa.inputs(prepared)
    if (plan["schema"] != diag.SCHEMA or plan["inputs"] != pins
            or plan["reader_revision"] != qa.READER_REV
            or plan["packer_sha"] != qa.PACKER_SHA):
        raise ValueError("plan identity drift")
    count, predict, usage = qa.load_reader(model)
    rows = []
    for (q, rec), p in zip(cases, plan["rows"], strict=True):
        if p["case_id"] != q["case_id"] or p["ids"] != diag.ids_for(q, rec):
            raise ValueError("plan candidate drift")
        source = turns(rec)
        spans = p["spans"]
        if any(k not in p["ids"] for k, _, _ in spans):
            raise ValueError("out-of-pool citation")
        prompt = qa.packet_text(q["question"], q["question_date"], spans, source) if spans else None
        if (count(prompt) if prompt else 0) != p["input"]:
            raise ValueError("plan count drift")
        row = read_one(prompt, spans, count, predict, blocked=p["status"])
        rows.append(dict(case_id=q["case_id"], **row))
        print("BLIND_BM25_CASE", len(rows), flush=True)
    validate_meter(rows, usage)
    if usage["calls"] != 20:
        raise ValueError("historical baseline dispatch count drift")
    return dict(schema=SCHEMA, arm="blind_bm25", plan_sha=plan_sha,
                usage=dict(usage), rows=rows)


def gold_plan(prepared, model, plan_path, plan_sha, blind_path, blind_sha, data):
    qa, diag, turns = reader_dependencies()
    blind = load_sealed(blind_path, blind_sha)
    validate_meter(blind["rows"], blind["usage"])
    if blind["schema"] != SCHEMA or blind["arm"] != "blind_bm25" or blind["plan_sha"] != plan_sha:
        raise ValueError("blind seal drift")
    audit = diag.score(prepared, plan_path, plan_sha, data, model)
    if audit["reproduced_projection_sha256"] != diag.PREVIOUS_PROJECTION:
        raise ValueError("historical planning projection mismatch")
    _, cases = qa.inputs(prepared)
    ids = {q["case_id"] for q, _ in cases}
    result = {}
    # Only the selected 50 development cases are projected. No reference
    # answers, question types or labels beyond source coordinates are saved.
    for raw in json.loads(data.read_text()):
        key = "case-" + stable(raw["question_id"])[:24]
        if key not in ids:
            continue
        required, unusable = qa.labelled_turn_ids(raw)
        result[key] = sorted(required) if required and not unusable and "_abs" not in raw["question_id"] else []
    if set(result) != ids or ids != {r["case_id"] for r in blind["rows"]}:
        raise ValueError("diagnostic cohort drift")
    return dict(schema=SCHEMA, blind_sha=blind_sha, plan_sha=plan_sha,
                baseline_projection=audit["reproduced_projection_sha256"], gold=result)


def oracle(prepared, model, gold_path, gold_sha):
    qa, diag, turns = reader_dependencies()
    gold = load_sealed(gold_path, gold_sha)
    _, cases = qa.inputs(prepared)
    if gold["schema"] != SCHEMA or set(gold["gold"]) != {q["case_id"] for q, _ in cases}:
        raise ValueError("oracle cohort drift")
    count, predict, usage = qa.load_reader(model)
    rows = []
    for q, rec in cases:
        key = q["case_id"]
        source = turns(rec)
        ids = gold["gold"][key]
        prompt, spans = None, []
        blocked = "unavailable_or_abstention"
        if ids and set(ids) <= set(source):
            spans = oracle_spans(source, ids)
            try:
                prompt = qa.packet_text(q["question"], q["question_date"], spans, source)
            except ValueError as exc:
                if str(exc) != "reserved control token in prompt":
                    raise
                blocked = "unsafe_input"
        row = read_one(prompt, spans, count, predict, blocked=blocked)
        rows.append(dict(case_id=key, **row))
        print("LABEL_ASSISTED_ORACLE_CASE", len(rows), flush=True)
    validate_meter(rows, usage)
    return dict(schema=SCHEMA, arm="label_assisted_oracle", blind_sha=gold["blind_sha"],
                gold_sha=gold_sha, baseline_projection=gold["baseline_projection"],
                usage=dict(usage), rows=rows)


def score(prepared, blind_path, blind_sha, oracle_path, oracle_sha, data, model, upstream):
    from . import v8_gpt_oss_official_probe as rubric
    from . import v8_gpt_oss_obligation_judge as runner
    if sha(data) != DATASET_SHA256:
        raise ValueError("dataset digest drift")
    b = load_sealed(blind_path, blind_sha)
    o = load_sealed(oracle_path, oracle_sha)
    if (b["schema"] != SCHEMA or o["schema"] != SCHEMA or b["arm"] != "blind_bm25"
            or o["arm"] != "label_assisted_oracle" or o["blind_sha"] != blind_sha
            or o["baseline_projection"] != EXPECTED_PROJECTION):
        raise ValueError("paired artifact drift")
    for a in (b, o):
        validate_meter(a["rows"], a["usage"])
    selected = {r["case_id"] for r in b["rows"]}
    by_arm = [{r["case_id"]: r for r in a["rows"]} for a in (b,o)]
    if any(set(a) != selected for a in by_arm):
        raise ValueError("selected development IDs drift")
    gold = {}
    for raw in json.loads(data.read_text()):
        key = "case-" + stable(raw["question_id"])[:24]
        if key in selected:
            gold[key] = raw
    if set(gold) != selected:
        raise ValueError("evaluator cohort drift")
    official = rubric.load_prompt(upstream)
    classify, usage = runner.open_classifier(
        model, 100, lambda row, axis: rubric.build_payload(official, row, axis),
        case_sensitive=False)
    report = []
    for key in sorted(selected):
        raw = gold[key]
        abstain = "_abs" in raw["question_id"]
        results = {}
        for arm, rows in zip(("blind_bm25","label_assisted_oracle"), by_arm, strict=True):
            r = rows[key]
            status = r["status"]
            verdict = "not_delivered"
            if status in ("hypothesis","abstain"):
                answer = r["answer"] if status == "hypothesis" else "ABSTAIN"
                row = (raw["question_type"],raw["question"],raw["answer"],answer,abstain,None)
                try:
                    decision, state = classify(row, "official")
                    verdict = ("correct" if decision else "incorrect") if state == "valid" else "unresolved"
                except ValueError as exc:
                    if str(exc) not in ("calibration allowance exceeded", "reserved control token"):
                        raise
                    verdict = "unresolved"
            results[arm] = dict(status=status, verdict=verdict, calls=r["calls"],
                               input=r["input"], output=r["output"], reader_ms=r["ms"],
                               literal=(int(" ".join(r["answer"].casefold().split()) == " ".join(raw["answer"].casefold().split()))
                                        if status == "hypothesis" and isinstance(raw["answer"], str) and not abstain else None),
                               cited_sources=len(r["cited"]))
        report.append(dict(case_id=key, category=raw["question_type"], abstain=abstain, arms=results))
        print("LOCAL_RUBRIC_CASE", len(report), flush=True)
    if len(report) != 50 or sum(r["abstain"] for r in report) != 6:
        raise ValueError("report cohort drift")
    summary = {}
    for arm in ("blind_bm25","label_assisted_oracle"):
        rows = [r["arms"][arm] for r in report]
        counts = Counter(r["verdict"] for r in rows)
        sent = sum(r["calls"] for r in rows)
        summary[arm] = dict(n=50, sent=sent, verdicts=dict(counts),
                            status=dict(Counter(r["status"] for r in rows)),
                            correct_on_sent=counts["correct"],
                            reader_usage=(b if arm == "blind_bm25" else o)["usage"])
    paired = [r for r in report if r["arms"]["label_assisted_oracle"]["calls"]]
    return dict(schema=SCHEMA, formal_gate=False, official_benchmark=False,
                scope="local-rubric development diagnostic only; oracle uses evaluator source labels, not a strategy",
                blind_sha=blind_sha, oracle_sha=oracle_sha, baseline_projection=o["baseline_projection"],
                judge_usage=dict(usage), summary=summary, paired_oracle_fit_n=len(paired),
                paired_correct={arm:sum(r["arms"][arm]["verdict"]=="correct" for r in paired)
                                for arm in ("blind_bm25","label_assisted_oracle")},
                cases=report)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("baseline","gold-plan","oracle","score"))
    for name in ("prepared","model","plan","blind","gold","oracle","data","upstream","output"):
        p.add_argument("--"+name, type=Path)
    for name in ("plan","blind","gold","oracle"):
        p.add_argument("--"+name+"-sha")
    a = p.parse_args()
    if a.command == "baseline":
        result = baseline(a.prepared,a.model,a.plan,a.plan_sha)
    elif a.command == "gold-plan":
        result = gold_plan(a.prepared,a.model,a.plan,a.plan_sha,a.blind,a.blind_sha,a.data)
    elif a.command == "oracle":
        result = oracle(a.prepared,a.model,a.gold,a.gold_sha)
    else:
        result = score(a.prepared,a.blind,a.blind_sha,a.oracle,a.oracle_sha,a.data,a.model,a.upstream)
    save(a.output,result)
    print("PROBE_SEAL",a.command,sha(a.output),flush=True)


if __name__ == "__main__":
    main()
