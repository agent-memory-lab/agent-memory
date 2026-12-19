"""One-off #71 development replay. Only a fixed public model runs locally.

The baseline trace is an immutable coordinate source. Query labels enter after
blind answers freeze. No raw text or predictions are written to artifacts.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
from time import perf_counter

from . import v8_reader_capacity as cap
from . import v8_reader_delivery as delivery
from . import v8_semantic_local as local
from .v8_adaptive_handoff import choose_plan
from .public_retrieval import DATASET_SHA256, stable, sha

TRACE = "6efaa0b776a5b20cb072d4df5d220bb1fb0002170ac9bb71849c7b12100cb47e"
CAPACITY = "5f85910c7de3a45f29c4cfa3337d2654e4536b95120e09dfc381274f32a01f24"
TEMPORAL = re.compile(r"\b(when|before|after|since|between|ago|earlier|later|first|last|latest|"
                      r"currently|now|date|how long|days?|weeks?|months?|years?)\b", re.I)
MAX_INPUT, MAX_OUTPUT = 1024, 48


def observe(prompt, count, generate):
    record = dict(calls=0, input=0, output=0, literal=None, ms=0)
    if prompt is None:
        return dict(record, status="no_plan")
    n = count(prompt)
    if type(n) is not int or n <= 0:
        raise ValueError("invalid template cost")
    if n > MAX_INPUT:
        return dict(record, status="over_budget", required=n)
    start = perf_counter()
    answer, used, out = generate(prompt, MAX_OUTPUT)
    if used != n or not 0 < out <= MAX_OUTPUT:
        raise ValueError("model usage drift")
    literal = delivery.literal_digest(answer)
    status = ("empty" if not literal else "abstain" if answer.strip().casefold() == "abstain"
              else "hypothesis")
    return dict(status=status, calls=1, input=used, output=out,
                literal=literal if status == "hypothesis" else None,
                ms=round(1000 * (perf_counter() - start), 2))


def replay(row, base, query, record, count, generate):
    question = query["question"]
    cap.pieces_for(row, question, record)
    sources = delivery.turns(record)
    plans = row["handoff"]
    chosen, reason = choose_plan(plans["384"], lambda: plans["512"])
    initial = base["native_plans"]["compact_native"]["spans"]
    arms = {"empty": [], "compact": initial, "fixed384": plans["384"]["spans"],
            "fixed512": plans["512"]["spans"], "adaptive": chosen["spans"],
            "adaptive_time": chosen["spans"]}
    receipts, cache = {}, {}
    for name, spans in arms.items():
        if any(k not in row["pool"] for k, _, _ in spans):
            raise ValueError("non-candidate source")
        date = query["question_date"] if name == "adaptive_time" and TEMPORAL.search(question) else None
        prompt = (cap.native_text(question, spans, sources, question_date=date)
                  if spans or name == "empty" else None)
        if prompt not in cache:
            cache[prompt] = observe(prompt, count, generate)
        receipts[name] = dict(cache[prompt], spans=spans, dated=bool(date and spans))
    return dict(case_id=row["case_id"], reason=reason, arms=receipts,
                executions=sum(v["calls"] for v in cache.values()))


def run(root, model, data):
    rows, queries, records = cap.frozen_inputs(root / "prepared", root / "trace.json", TRACE)
    path = root / "capacity-trace.json"
    if sha(path) != CAPACITY:
        raise ValueError("unexpected capacity trace")
    archived = json.loads(path.read_bytes())
    if archived["baseline_sha"] != TRACE or len(archived["rows"]) != len(rows):
        raise ValueError("trace identity mismatch")
    old = {r["case_id"]: r for r in archived["rows"]}
    manifest = json.loads((root / "pins.json").read_bytes())
    if {p.name for p in model.iterdir()} != set(manifest["files"]) or any(
            sha(model / k) != v for k, v in manifest["files"].items()):
        raise ValueError("model byte mismatch")
    generate, count, runtime = local.load_local_judge(model)
    frozen = []
    for row in rows:
        key = row["case_id"]
        frozen.append(replay(row, old[key], queries[key], records[key], count, generate))
        if len(frozen) % 10 == 0:
            print("blind cases completed", len(frozen), flush=True)
    blind = root / "blind.json"
    cap.dev.write_new(blind, dict(rows=frozen, runtime=runtime, trace=TRACE, model=manifest,
                                  max_input=MAX_INPUT, max_output=MAX_OUTPUT))
    digest = sha(blind)
    if sha(data) != DATASET_SHA256:
        raise ValueError("dataset mismatch")
    truth = {key: r for r in json.loads(data.read_bytes())
             if (key := "case-" + stable(r["question_id"])[:24]) in queries}
    if set(truth) != set(queries) or sha(blind) != digest:
        raise ValueError("cohort or freeze mismatch")
    results, totals = [], {}
    for row in json.loads(blind.read_bytes())["rows"]:
        key = row["case_id"]
        item = truth[key]
        abstain = "_abs" in item["question_id"]
        gold = {} if abstain else delivery.labels(item)
        reference = delivery.literal_digest(item["answer"]) if gold else None
        arms = row["arms"]
        arms["flan_compact"] = dict(old[key]["arms"]["compact_native"],
                                    spans=arms["compact"]["spans"])
        if gold:
            # Separate diagnostic using complete annotated turns, never answer text.
            sources = delivery.turns(records[key])
            spans = [[k, 0, len(sources[k].text)] for k in sorted(gold)]
            prompt = cap.native_text(queries[key]["question"], spans, sources)
            arms["labelled"] = dict(observe(prompt, count, generate), spans=spans)
        scores = {}
        for name, rec in arms.items():
            covered = delivery.coverage(rec["spans"] if rec["calls"] else [], gold)
            hit = int(bool(reference) and reference == rec["literal"])
            scores[name] = dict(calls=rec["calls"], input=rec["input"], output=rec["output"],
                                exact=hit, full=covered["all_full"], turns=covered["full_turns"],
                                comparable=int(bool(reference)), exact_full=hit * covered["all_full"],
                                false_proposal=int(abstain and rec["status"] == "hypothesis"),
                                explicit_abstain=int(rec["status"] == "abstain"),
                                dated=int(rec.get("dated", False)), over_budget=int(rec["status"] == "over_budget"))
            totals.setdefault(name, Counter()).update(scores[name])
        results.append(dict(case_id=key, category=item["question_type"], abstain=abstain, arms=scores))
    report = dict(cases=results, totals=totals, frozen_sha256=digest, model=manifest["model_id"],
                  blind_executions=sum(r["executions"] for r in frozen), answer_accuracy=None,
                  citation_entailment=None, official_score_equivalent=False)
    cap.dev.write_new(root / "report.json", report)
    print(json.dumps(totals, sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("data", type=Path)
    args = parser.parse_args()
    run(args.root, args.model, args.data)
