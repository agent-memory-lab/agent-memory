"""Exact Qwen Reader-input budgets on the sealed R12 development pool.

No generation, live delivery or QA. Reuse the BGE ordering, retain the fixed
2048 estimated-content and ten-item caps. Vary full input independently.
"""
import argparse
from collections import Counter
from dataclasses import replace
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re

from agent_memory.domain import MemoryQuery, MemoryScope
from agent_memory.retrieval.evidence_research_contracts import QueryContract, ResearchLimits
from . import candidate_attribution as diag, development_retrieval as dev
from . import v8_window_semantic as semantic
from .core import core_identity
from .public_retrieval import BlindSession, DATASET_SHA256, sha, stable
from .v8_ranked_pair import _pack, reader_prompt
from .v8_native_smoke import WEIGHTS, TEMPLATE

PROTOCOL = "r12-observed-whole-window-reader-budget/1"
SEMANTIC_HEAD = "3bbf0fa03105d30c4acb94cee217403fa53ce6b0"
SEMANTIC_SHA = "3e617bd1c8ba4f5ce0538218e406550c94afd52cb822bd6e6bde4b5259e358ac"
CAPS = (256, 512, 1024, 2048)
UNSAFE = re.compile(r"<\||</?think>", re.I)


def render(prompt):
    if UNSAFE.search(prompt):
        raise ValueError("reserved control marker")
    system, body = prompt.split("INPUT_JSON=", 1)
    return (f"<|im_start|>system\n{system}INPUT_JSON=<|im_end|>\n<|im_start|>user\n{body}"
            "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n")


def counter(path):
    import llama_cpp
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != WEIGHTS:
            raise ValueError("Reader weight identity mismatch")
    if llama_cpp.__version__ != "0.3.23":
        raise ValueError("Reader tokenizer version mismatch")
    model = llama_cpp.Llama(model_path=str(path), vocab_only=True, n_ctx=512,
                           n_threads=2, n_gpu_layers=0, verbose=False)
    if (model.metadata.get("general.architecture") != "qwen35"
            or hashlib.sha256(model.metadata["tokenizer.chat_template"].encode()).hexdigest() != TEMPLATE):
        raise ValueError("Reader template identity mismatch")
    def count(prompt):
        return len(model.tokenize(render(prompt).encode(), add_bos=False, special=True))
    def content(text):
        return len(model.tokenize(text.encode(), add_bos=False, special=False))
    return count, content


def visible_orders(question, windows, pool, order):
    cutoff = datetime.fromisoformat(question["question_date"])
    if cutoff.utcoffset() is None:
        raise ValueError("missing question timezone")
    eligible, excluded = {}, Counter()
    for key in pool:
        row = windows[key]
        when = datetime.fromisoformat(row["occurred_at"])
        if when.utcoffset() is None:
            raise ValueError("missing source timezone")
        if when > cutoff:
            excluded["after_cutoff"] += 1
        elif UNSAFE.search(row["text"]):
            excluded["control_marker"] += 1
        else:
            eligible[key] = BlindSession(key, row["occurred_at"], row["text"])
    order = semantic.checked_order(order, pool)
    return (tuple(eligible.values()), tuple(eligible[k] for k in order if k in eligible),
            dict(excluded), cutoff)


def packet(contract, order, count, content, cap):
    empty = count(reader_prompt(contract, (), compact_references=True))
    if type(empty) is not int or empty <= 0:
        raise ValueError("invalid empty template counter")
    if empty > cap:
        return {"status": "template_over_cap", "empty_tokens": empty, "input_tokens": 0,
                "content_tokens": 0, "selected": []}
    chosen = _pack(contract, order, count, cap, compact_references=True)
    total = count(reader_prompt(contract, chosen, compact_references=True))
    if type(total) is not int or not 0 < total <= cap:
        raise ValueError("packed input exceeds exact cap")
    return {"status": "selected" if chosen else "empty_packet", "empty_tokens": empty,
            "input_tokens": total, "content_tokens": sum(content(t.text) for t in chosen),
            "selected": [t.source_id for t in chosen]}


def inputs(prepared, source, ranked):
    selected, manifest, old = semantic.load_control(prepared, source)
    run = json.loads(ranked.read_text(encoding="utf-8"))
    expected = {"protocol": semantic.PROTOCOL, "source_head": semantic.SOURCE_HEAD,
                "source_sha256": sha(source), "prepared_manifest_sha256": manifest,
                "model_sha256": semantic.MODEL_SHA256, "tokenizer_sha256": semantic.TOKENIZER_SHA256,
                "reader_calls": 0, "paid_model_api_calls": 0}
    if sha(ranked) != SEMANTIC_SHA or any(run.get(k) != v for k,v in expected.items()):
        raise ValueError("semantic archive identity mismatch")
    previous, current = run["core_identity"], core_identity()
    if (previous["git_revision"] != SEMANTIC_HEAD or previous["files"] != current["files"]
            or any(current["experiment_files"].get(k) != v for k,v in previous["experiment_files"].items())):
        raise ValueError("semantic source drift")
    rows = {r["case_id"]: r for r in run["rows"]}
    if len(rows) != len(run["rows"]) or set(rows) != selected:
        raise ValueError("semantic cohort mismatch")
    return selected, manifest, old, rows


def collect(prepared, source, ranked, count, content):
    selected, manifest, old, ranks = inputs(prepared, source, ranked)
    queries = dev.read_selected(prepared / "queries.jsonl", selected)
    corpus = dev.read_selected(prepared / "corpus.jsonl", selected)
    rows = []
    for cid in sorted(selected):
        q = queries[cid]
        if set(q) != {"case_id", "question", "question_date"}:
            raise ValueError("unexpected query fields")
        windows = dev.make_windows(corpus.pop(cid), window_mode="turn-aligned")
        trace = old[cid]["stages"]
        pool = semantic.whole_pool(windows, trace["reranked_exact"], trace["packing_input_upper_bound"])
        control, reranked, excluded, cutoff = visible_orders(q, windows, pool, ranks[cid]["order"])
        arms = {}
        if UNSAFE.search(q["question"]):
            for cap in CAPS:
                arms[str(cap)] = {a: {"status": "question_control_marker", "empty_tokens": None,
                                      "input_tokens": 0, "content_tokens": 0, "selected": []}
                                  for a in ("control", "semantic")}
        else:
            query = MemoryQuery(MemoryScope("public-development"), q["question"],
                limit=dev.ITEM_LIMIT, token_budget=dev.TOKEN_BUDGET, request_id=cid,
                known_at=cutoff, include_current_state=False)
            contract = replace(QueryContract.for_question(query),
                               limits=ResearchLimits(max_evidence_items=dev.ITEM_LIMIT))
            for cap in CAPS:
                arms[str(cap)] = {a: packet(contract, order, count, content, cap)
                    for a, order in (("control", control), ("semantic", reranked))}
        rows.append({"case_id": cid, "pool_size": len(pool), "eligible_size": len(control),
                     "excluded": excluded, "caps": arms})
    return {"protocol": PROTOCOL, "source_sha256": sha(source), "semantic_sha256": sha(ranked),
            "prepared_manifest_sha256": manifest, "core_identity": core_identity(),
            "weights_sha256": WEIGHTS, "template_sha256": TEMPLATE,
            "full_input_caps": list(CAPS), "estimated_content_cap": dev.TOKEN_BUDGET,
            "item_cap": dev.ITEM_LIMIT, "compact_references": True,
            "reader_generation_calls": 0, "paid_model_api_calls": 0, "rows": rows}


def score(prepared, source, ranked, result, data, count, content):
    from .answer_turn_coverage import labelled_turn_ranges
    run = json.loads(result.read_text(encoding="utf-8"))
    # Recompute the sealed label-free selection before loading evaluator labels.
    if run != collect(prepared, source, ranked, count, content):
        raise ValueError("sealed packet replay mismatch")
    selected, _ = dev.pinned_inputs(prepared, score=True)
    if sha(data) != DATASET_SHA256:
        raise ValueError("dataset mismatch")
    gold = dev.read_selected(prepared / "gold.evaluator-only.jsonl", selected)
    corpus = dev.read_selected(prepared / "corpus.jsonl", selected)
    cases = {}
    for record in json.loads(data.read_text(encoding="utf-8")):
        cid = "case-" + stable(record["question_id"])[:24]
        if cid in selected:
            cases[cid] = record
    if set(cases) != selected:
        raise ValueError("incomplete evaluator cohort")
    totals = {str(cap): {a: Counter() for a in ("control", "semantic", "paired")} for cap in CAPS}
    rows, excluded, labelled = [], Counter(), 0
    for row in run["rows"]:
        cid = row["case_id"]
        if gold[cid]["split"] != "development":
            raise ValueError("holdout is forbidden")
        windows = dev.make_windows(corpus.pop(cid), window_mode="turn-aligned")
        labels, unusable = labelled_turn_ranges(cases.pop(cid))
        answerable = not gold[cid]["abstention"] and not unusable and bool(labels)
        if not answerable:
            excluded["abstention" if gold[cid]["abstention"] else "unusable" if unusable else "missing"] += 1
        scored = {}
        for cap, arms in row["caps"].items():
            scored[cap] = {}
            for arm, entry in arms.items():
                stat = totals[cap][arm]
                stat["cases"] += 1
                stat[entry["status"]] += 1
                stat["input_tokens"] += entry["input_tokens"]
                stat["content_tokens"] += entry["content_tokens"]
                complete = None
                full = None
                if answerable:
                    spans = {k: [[0, len(windows[k]["text"])]] for k in entry["selected"]}
                    hits = diag.original_turn_hits(spans, windows, labels)
                    if cap == str(CAPS[0]) and arm == "control":
                        labelled += len(hits)
                    full = sum(h == n for h,n in hits)
                    complete = bool(hits) and all(h == n for h,n in hits)
                    stat["answerable"] += 1
                    stat["full_turns"] += full
                    stat["all_turns"] += complete
                scored[cap][arm] = {**entry, "full_turns": full, "all_turns": complete}
            if answerable:
                a,b = (scored[cap][k]["all_turns"] for k in ("control", "semantic"))
                totals[cap]["paired"]["repaired"] += not a and b
                totals[cap]["paired"]["regressed"] += a and not b
        rows.append({"case_id": cid, "answerable": answerable, "caps": scored})
    if len(rows) != 50 or labelled != 79 or excluded != {"abstention": 6}:
        raise ValueError("evaluator cohort mismatch")
    return {"protocol": PROTOCOL, "packets_sha256": sha(result), "labelled_turns": labelled,
            "excluded": dict(excluded), "aggregate": totals, "per_case": rows,
            "limitations": "Rank-only whole-window replay, exact full Reader input count, no generation or live authorization."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("collect", "score"))
    for name in ("prepared", "source", "ranked", "model", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--result", type=Path)
    parser.add_argument("--data", type=Path)
    a = parser.parse_args()
    count, content = counter(a.model)
    if a.command == "collect":
        if a.result or a.data or (a.prepared / "gold.evaluator-only.jsonl").exists():
            raise ValueError("gold must be isolated during collection")
        value = collect(a.prepared, a.source, a.ranked, count, content)
    else:
        if not a.result or not a.data:
            raise ValueError("sealed result and evaluator data required")
        value = score(a.prepared, a.source, a.ranked, a.result, a.data, count, content)
        print(json.dumps(value["aggregate"]), flush=True)
    dev.write_new(a.output, value)


if __name__ == "__main__":
    main()
