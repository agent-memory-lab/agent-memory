"""R12: same observed whole-window pool, pinned BGE rank, blind shadow replay.

Only the frozen 50-case public development cohort is eligible. No new retrieval,
Reader, paid model API, production delivery, or holdout predictions.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
from time import perf_counter

from . import candidate_attribution as diag, development_retrieval as dev
from .core import core_identity
from .public_retrieval import BlindSession, DATASET_REVISION, DATASET_SHA256, sha, stable
from .v8_retrieval_rerank import CrossEncoderRanker, MODEL_SHA256, TOKENIZER_SHA256

SOURCE_HEAD = "c0b5ae0204c597eb5923f7399a8279b3d6944581"
PROTOCOL = "r12-observed-whole-window-bge/1"
ARMS = ("rank", "full", "rank_guarded")
MAX_CALLS = 3000
MAX_INPUT = 12000000


def whole_pool(windows, ranked, bound):
    if not ranked.keys() <= windows.keys() or not ranked.keys() <= bound.keys():
        raise ValueError("unobserved source")
    for key, spans in ranked.items():
        dev.merged_length(spans, len(windows[key]["text"]))
    return {key: [(0, len(windows[key]["text"]))] for key, spans in ranked.items()
            if (0, len(windows[key]["text"])) in map(tuple, spans)}


def checked_order(order, pool):
    order = tuple(order)
    if len(order) != len(pool) or set(order) != set(pool):
        raise ValueError("reranker must preserve the exact whole-window pool")
    return order


def packs(question, windows, pool, order):
    ranked = {key: pool[key] for key in checked_order(order, pool)}
    result = diag.blind_joint_shadow(question, windows, ranked, pool, rank_ablation=True)
    return {arm: result[arm] for arm in ARMS}


def load_control(prepared, source):
    selected, manifest = dev.pinned_inputs(prepared)
    run = json.loads(source.read_text(encoding="utf-8"))
    expected = {"protocol": diag.PROTOCOL, "window_mode": "turn-aligned",
                "split": "development", "cases": 50, "joint_shadow": True,
                "rank_ablation": True, "dataset_revision": DATASET_REVISION,
                "dataset_sha256": DATASET_SHA256, "prepared_manifest_sha256": manifest,
                "runner_sha256": sha(Path(diag.__file__)),
                "estimated_content_token_cap": dev.TOKEN_BUDGET,
                "item_limit": dev.ITEM_LIMIT, "window_token_cap": dev.CHUNK_BUDGET}
    if any(run.get(k) != v for k, v in expected.items()):
        raise ValueError("control protocol mismatch")
    old, now = run["core_identity"], core_identity()
    if (old["git_revision"] != SOURCE_HEAD or old["files"] != now["files"]
            or any(now["experiment_files"].get(k) != v for k, v in old["experiment_files"].items())):
        raise ValueError("control source drift")
    rows = {r["case_id"]: r for r in run["rows"]}
    if len(rows) != len(run["rows"]) or set(rows) != selected:
        raise ValueError("control cohort mismatch")
    return selected, manifest, rows


def replay(prepared, source, output, model_dir):
    selected, manifest, old = load_control(prepared, source)
    queries = dev.read_selected(prepared / "queries.jsonl", selected)
    corpus = dev.read_selected(prepared / "corpus.jsonl", selected)
    ranker = CrossEncoderRanker.pinned(model_dir, max_calls=MAX_CALLS, max_input=MAX_INPUT)
    rows = []
    for cid in sorted(selected):
        q = queries[cid]
        if set(q) != {"case_id", "question", "question_date"}:
            raise ValueError("unexpected query fields")
        windows = dev.make_windows(corpus.pop(cid), window_mode="turn-aligned")
        trace = old[cid]["stages"]
        pool = whole_pool(windows, trace["reranked_exact"], trace["packing_input_upper_bound"])
        control = packs(q["question"], windows, pool, pool)
        # Compare round-tripped JSON because coordinates were tuples before sealing.
        if json.loads(json.dumps(control)) != {a: old[cid]["joint_shadow"][a] for a in ARMS}:
            raise ValueError("control packing replay mismatch")
        start = perf_counter()
        order = checked_order(ranker(q["question"], tuple(
            BlindSession(k, windows[k]["occurred_at"], windows[k]["text"]) for k in pool)), pool)
        elapsed = perf_counter() - start
        semantic = packs(q["question"], windows, pool, order)
        rows.append({"case_id": cid, "order": list(order), "control": control,
                     "semantic": semantic, "reranking_seconds": elapsed})
        print(json.dumps({"completed_cases": len(rows), "usage": dict(ranker.usage)}), flush=True)
    dev.write_new(output, {"protocol": PROTOCOL, "source_head": SOURCE_HEAD,
        "source_sha256": sha(source), "prepared_manifest_sha256": manifest,
        "core_identity": core_identity(), "model_sha256": MODEL_SHA256,
        "tokenizer_sha256": TOKENIZER_SHA256, "usage": dict(ranker.usage),
        "reader_calls": 0, "paid_model_api_calls": 0, "rows": rows})


def score(prepared, source, results, data, output):
    from .answer_turn_coverage import labelled_turn_ranges
    from agent_memory.retrieval.packing import token_estimate
    selected, manifest, old = load_control(prepared, source)
    dev.pinned_inputs(prepared, score=True)
    if sha(data) != DATASET_SHA256:
        raise ValueError("dataset mismatch")
    run = json.loads(results.read_text(encoding="utf-8"))
    expected = {"protocol": PROTOCOL, "source_head": SOURCE_HEAD, "source_sha256": sha(source),
        "prepared_manifest_sha256": manifest, "core_identity": core_identity(),
        "model_sha256": MODEL_SHA256, "tokenizer_sha256": TOKENIZER_SHA256,
        "reader_calls": 0, "paid_model_api_calls": 0}
    if any(run.get(k) != v for k, v in expected.items()):
        raise ValueError("semantic run identity mismatch")
    usage = run["usage"]
    if (not 0 < usage["calls"] == usage["attempted_calls"] <= MAX_CALLS
            or not 0 < usage["padded_input"] == usage["attempted_padded_input"] <= MAX_INPUT
            or usage["input"] != usage["attempted_input"]):
        raise ValueError("incomplete or over-budget reranking")
    rows = {r["case_id"]: r for r in run["rows"]}
    if len(rows) != len(run["rows"]) or set(rows) != selected:
        raise ValueError("incomplete semantic cohort")
    corpus = dev.read_selected(prepared / "corpus.jsonl", selected)
    queries = dev.read_selected(prepared / "queries.jsonl", selected)
    gold = dev.read_selected(prepared / "gold.evaluator-only.jsonl", selected)
    cases = {}
    for record in json.loads(data.read_text(encoding="utf-8")):
        cid = "case-" + stable(record["question_id"])[:24]
        if cid in selected:
            cases[cid] = record
    if set(cases) != selected:
        raise ValueError("incomplete labels")
    report, excluded = [], Counter()
    source_rows = completed = 0
    for cid in sorted(selected):
        if gold[cid]["split"] != "development":
            raise ValueError("holdout is forbidden")
        windows = dev.make_windows(corpus.pop(cid), window_mode="turn-aligned")
        trace = old[cid]["stages"]
        pool = whole_pool(windows, trace["reranked_exact"], trace["packing_input_upper_bound"])
        source_rows += len(pool)
        completed += bool(pool)
        row = rows[cid]
        for arm_name, order in (("control", pool), ("semantic", row["order"])):
            if json.loads(json.dumps(packs(queries[cid]["question"], windows, pool, order))) != row[arm_name]:
                raise ValueError("sealed selection does not replay")
        labels, unusable = labelled_turn_ranges(cases.pop(cid))
        if gold[cid]["abstention"] or unusable or not labels:
            excluded["abstention" if gold[cid]["abstention"] else "unusable" if unusable else "missing"] += 1
            continue
        scored = {}
        for arm_name in ("control", "semantic"):
            for arm, entry in row[arm_name].items():
                spans = entry["delivery"]["window_spans"]
                if any(k not in pool or parts != [[0, len(windows[k]["text"])]] for k, parts in spans.items()):
                    raise ValueError("not observed whole evidence")
                cost = sum(token_estimate(windows[k]["text"]) for k in spans)
                if cost > dev.TOKEN_BUDGET or len(spans) > dev.ITEM_LIMIT:
                    raise ValueError("selection exceeds budget")
                turns = diag.original_turn_hits(spans, windows, labels)
                scored[arm_name + "_" + arm] = {"full_turns": sum(h == n for h, n in turns),
                    "all_turns": all(h == n for h, n in turns), "estimated_content_tokens": cost}
        report.append({"case_id": cid, "labelled_turns": len(turns), "arms": scored})
    if (usage["source_rows"] != source_rows or usage["completed_cases"] != completed
            or len(report) != 44 or sum(r["labelled_turns"] for r in report) != 79
            or excluded != {"abstention": 6}):
        raise ValueError("cohort or usage reconciliation failed")
    aggregate = {}
    for arm in ARMS:
        a = [r["arms"]["control_" + arm] for r in report]
        b = [r["arms"]["semantic_" + arm] for r in report]
        aggregate[arm] = {"control_full": sum(x["full_turns"] for x in a),
            "semantic_full": sum(x["full_turns"] for x in b),
            "control_all": sum(x["all_turns"] for x in a),
            "semantic_all": sum(x["all_turns"] for x in b),
            "repaired": sum(not x["all_turns"] and y["all_turns"] for x,y in zip(a,b,strict=True)),
            "regressed": sum(x["all_turns"] and not y["all_turns"] for x,y in zip(a,b,strict=True)),
            "control_tokens": sum(x["estimated_content_tokens"] for x in a),
            "semantic_tokens": sum(x["estimated_content_tokens"] for x in b)}
    dev.write_new(output, {**expected, "results_sha256": sha(results), "usage": usage,
        "aggregate": aggregate, "excluded": dict(excluded), "per_case": report,
        "limitations": "Estimated content budget and original-turn coverage only; no QA or live authorization."})
    print(json.dumps(aggregate), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("replay", "score"):
        a = sub.add_parser(name)
        for key in ("prepared", "source", "output"):
            a.add_argument("--" + key, type=Path, required=True)
        if name == "replay":
            a.add_argument("--model-dir", type=Path, required=True)
        else:
            for key in ("results", "data"):
                a.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    if args.command == "replay":
        replay(args.prepared, args.source, args.output, args.model_dir)
    else:
        score(args.prepared, args.source, args.results, args.data, args.output)


if __name__ == "__main__":
    main()
