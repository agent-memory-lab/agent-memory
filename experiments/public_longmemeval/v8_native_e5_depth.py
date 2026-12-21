"""Native E5 candidate replay on the frozen 50-case development cohort.

Reuses the deployed E5 adapter, whole-event SQLite index and routed model
receipts. No model-generated facts, answer generation, or default changes.
The BM25 control is the same all-role prefix/length guard as candidate depth.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import datetime
from fractions import Fraction
import json
from pathlib import Path
import tempfile
from time import perf_counter

from agent_memory import MemoryScope
from agent_memory.domain import MemoryEvent
from agent_memory.sqlite import SQLiteMemoryRepository
from agent_memory.retrieval.sqlite_semantic import SQLiteSemanticIndex
from agent_memory.retrieval.sqlite_event_windows import windows
from agent_memory_local_models.e5 import E5SmallV2, SPEC, MODEL_REVISION
from examples.v8_e5_recall import deployment
from .public_retrieval import DATASET_SHA256, sha, stable
from .v8_candidate_depth import DEPTHS, MAX_CHARS, freeze, _read_selected, labelled_turn_ids

SCHEMA = "v8-native-e5-depth/1"
ARMS = ("bm25", "dense", "fusion")
MAX_EVENTS = 4096
MAX_WINDOWS = 100000


def sources(record):
    result = {}
    for session in record["sessions"]:
        for i, turn in enumerate(session["turns"]):
            key = f"{session['source_id']}.t{i:04d}"
            if key in result:
                raise ValueError("duplicate source")
            result[key] = (turn["role"] + ": " + turn["content"], session["occurred_at"])
    if not 0 < len(result) <= MAX_EVENTS:
        raise ValueError("source count outside reservation")
    return result


def candidate_arms(ranking, dense, depth):
    if depth not in DEPTHS:
        raise ValueError("unknown depth")
    lexical = [key for key, size in ranking[:depth] if size <= MAX_CHARS]
    semantic = dense[:depth]
    weights = {}
    for arm in (lexical, semantic):
        if len(set(arm)) != len(arm):
            raise ValueError("duplicate candidate")
        for rank, key in enumerate(arm, 1):
            weights[key] = weights.get(key, Fraction()) + Fraction(1, 60 + rank)
    fusion = sorted(weights, key=lambda key: (-weights[key], key))[:depth]
    return {"bm25": lexical, "dense": semantic, "fusion": fusion}


def batches(entries):
    batch, size = {}, 0
    for key, text, n in entries:
        if not 1 <= n <= 8:
            raise ValueError("invalid native window count")
        if size + n > 8:
            yield batch
            batch, size = {}, 0
        batch[key] = text
        size += n
    if batch:
        yield batch


def account_receipt(runtime, usage):
    # ModelRuntime retains only its last 128 attempts. Accumulate exactly one
    # receipt after each awaited, serial native embedding dispatch.
    receipt = runtime.receipts[-1]
    if (receipt.task != "embedding" or receipt.outcome != "completed"
            or type(receipt.counted_input) is not int or receipt.counted_input <= 0):
        raise ValueError("invalid native embedding receipt")
    usage["calls"] += 1
    usage["input_tokens"] += receipt.counted_input


async def replay(db, query, record, ranking, encoder, adapter, runtime, usage):
    original = sources(record)
    eligible = {key: pair for key, pair in original.items() if len(pair[0]) <= MAX_CHARS}
    for key, size in ranking:
        if len(original[key][0]) != size:
            raise ValueError("BM25 source size drift")
    scope = MemoryScope("development", session_id=query["case_id"])
    repo = SQLiteMemoryRepository(db)
    await repo.initialize()
    index = SQLiteSemanticIndex(repo, scope, encoder.vector_spec(), "g1", whole_events=True)
    await index.initialize()
    entries, rejected = [], []
    for key, (text, _) in eligible.items():
        parts = tuple(windows(text))
        # Count actual E5 input with the deployed tokenizer. Rejection is
        # explicit and does not remove a source from the lexical arm.
        try:
            adapter.count_tokens(tuple("passage: " + p for p in parts))
        except ValueError:
            rejected.append(key)
            continue
        usage["windows"] += len(parts)
        if usage["windows"] > MAX_WINDOWS:
            raise ValueError("global window reservation exceeded")
        entries.append((key, text, len(parts)))
    # Store every length-eligible original, including dense-only failures.
    started = perf_counter()
    async with repo.unit_of_work() as uow:
        for key, (text, timestamp) in eligible.items():
            time = datetime.fromisoformat(timestamp)
            await uow.append_event(MemoryEvent(scope, "agent.memory", text, id=key,
                                               occurred_at=time, ingested_at=time))
    for batch in batches(entries):
        if await index.index_events(batch, encoder) != len(batch):
            raise ValueError("incomplete index commit")
        account_receipt(runtime, usage)
    build_ms = round((perf_counter() - started) * 1000)
    started = perf_counter()
    q = await encoder.embed_query(query["question"])
    account_receipt(runtime, usage)
    hits = await index.search(q, scope, limit=DEPTHS[-1])
    search_ms = round((perf_counter() - started) * 1000)
    indexed = {key for key, _, _ in entries}
    for hit in hits:
        key = hit.item.id
        if (hit.scope != scope or key not in indexed or hit.item.text != original[key][0]
                or hit.source_event_ids != (key,)):
            raise ValueError("native source mismatch")
    dense = [hit.item.id for hit in hits if hit.score > 0]
    if len(set(dense)) != len(dense):
        raise ValueError("duplicate semantic hit")
    return {"case_id": query["case_id"], "ranking": ranking, "dense": dense,
            "indexed": sorted(indexed), "token_rejected": sorted(rejected),
            "length_rejected": len(original) - len(eligible),
            "build_ms": build_ms, "search_ms": search_ms,
            "arms": {str(d): candidate_arms(ranking, dense, d) for d in DEPTHS}}


async def run(prepared, model_dir):
    blind = freeze(prepared)
    selected = {row["case_id"] for row in blind["rows"]}
    records = _read_selected(prepared / "corpus.jsonl", selected)
    queries = _read_selected(prepared / "queries.jsonl", selected)
    adapters = []
    def adapter_factory(path):
        adapter = E5SmallV2(path)
        adapters.append(adapter)
        return adapter
    runtime, encoder = deployment(model_dir, adapter=adapter_factory)
    if len(adapters) != 1:
        raise ValueError("unexpected deployment")
    usage = Counter()
    rows = []
    for row in blind["rows"]:
        key = row["case_id"]
        with tempfile.TemporaryDirectory() as root:
            result = await replay(Path(root) / "events.db", queries.pop(key),
                                  records.pop(key), row["ranking"], encoder, adapters[0], runtime, usage)
        rows.append(result)
        print("E5_CASE", len(rows), "indexed", len(result["indexed"]),
              "token_rejected", len(result["token_rejected"]), flush=True)
    return {"schema": SCHEMA, "dataset": DATASET_SHA256, "inputs": blind["inputs"],
            "model": SPEC.model, "model_revision": MODEL_REVISION,
            "embedding_version": encoder.vector_spec().embedding_version,
            "windows": usage["windows"], "calls": usage["calls"],
            "input_tokens": usage["input_tokens"], "metering": "per-dispatch-receipt/1",
            "rows": rows}


def validate_row(row, expected, record):
    if row["case_id"] != expected["case_id"] or row["ranking"] != expected["ranking"]:
        raise ValueError("frozen BM25 drift")
    original = sources(record)
    eligible = {k for k, (t, _) in original.items() if len(t) <= MAX_CHARS}
    indexed, rejected = set(row["indexed"]), set(row["token_rejected"])
    if (len(indexed) != len(row["indexed"]) or len(rejected) != len(row["token_rejected"])
            or indexed & rejected or indexed | rejected != eligible
            or row["length_rejected"] != len(original) - len(eligible)):
        raise ValueError("source accounting drift")
    dense = row["dense"]
    if len(dense) > DEPTHS[-1] or len(set(dense)) != len(dense) or not set(dense) <= indexed:
        raise ValueError("invalid dense candidate")
    if row["arms"] != {str(d): candidate_arms(row["ranking"], dense, d) for d in DEPTHS}:
        raise ValueError("fusion or budget drift")
    entries = [(key, text, len(tuple(windows(text))))
               for key, (text, _) in original.items() if key in indexed]
    return {"windows": sum(n for _, _, n in entries),
            "calls": sum(1 for _ in batches(entries)) + 1}


def validate_meter(artifact, expected):
    if (artifact.get("metering") != "per-dispatch-receipt/1"
            or type(artifact.get("windows")) is not int
            or type(artifact.get("calls")) is not int
            or type(artifact.get("input_tokens")) is not int
            or artifact["windows"] != expected["windows"]
            or artifact["calls"] != expected["calls"]
            or not 1 <= artifact["windows"] <= MAX_WINDOWS
            or not artifact["calls"] <= artifact["input_tokens"] <= 4096 * artifact["calls"]):
        raise ValueError("incomplete or inconsistent dispatch meter")


def coverage(row, required):
    n = len(required)
    return {d: {name: {"hits": len(required.intersection(ids)),
                       "complete": int(bool(n) and required <= set(ids)), "count": len(ids)}
                for name, ids in arms.items()} for d, arms in row["arms"].items()}


def score(prepared, frozen, digest, data):
    if sha(frozen) != digest:
        raise ValueError("frozen trace hash mismatch")
    artifact = json.loads(frozen.read_text(encoding="utf-8"))
    blind = freeze(prepared)
    if (artifact["schema"] != SCHEMA or artifact["dataset"] != DATASET_SHA256
            or artifact["inputs"] != blind["inputs"] or artifact["model"] != SPEC.model
            or artifact["model_revision"] != MODEL_REVISION
            or len(artifact["rows"]) != len(blind["rows"])):
        raise ValueError("frozen experiment identity mismatch")
    selected = {row["case_id"] for row in blind["rows"]}
    records = _read_selected(prepared / "corpus.jsonl", selected)
    rows, expected_meter = {}, Counter()
    for row, expected in zip(artifact["rows"], blind["rows"], strict=True):
        key = expected["case_id"]
        expected_meter.update(validate_row(row, expected, records.pop(key)))
        rows[key] = row
    validate_meter(artifact, expected_meter)
    if sha(data) != DATASET_SHA256:
        raise ValueError("dataset hash mismatch")
    # Evaluation labels are opened only after the blind artifact is verified.
    cases, unscored = [], 0
    for raw in json.loads(data.read_text(encoding="utf-8")):
        key = "case-" + stable(raw["question_id"])[:24]
        if key not in rows:
            continue
        row = rows.pop(key)
        required, unusable = labelled_turn_ids(raw)
        if "_abs" in raw["question_id"] or unusable or not required:
            unscored += 1
            continue
        cases.append({"case_id": key, "required": len(required),
                      "category": raw["question_type"], "coverage": coverage(row, required)})
    if rows or len(cases) != 44 or unscored != 6:
        raise ValueError("cohort drift")
    summary = {}
    for d in map(str, DEPTHS):
        summary[d] = {}
        for arm in ARMS:
            baseline = [c["coverage"][d]["bm25"]["complete"] for c in cases]
            results = [c["coverage"][d][arm] for c in cases]
            totals = Counter()
            for v, b in zip(results, baseline, strict=True):
                totals.update(v)
                totals["gained"] += int(v["complete"] > b)
                totals["lost"] += int(v["complete"] < b)
            summary[d][arm] = dict(totals)
    def percentile(field, p):
        values = sorted(r[field] for r in artifact["rows"])
        import math
        return values[math.ceil(p * len(values)) - 1]
    return {"schema": SCHEMA, "trace_sha256": digest, "scored": len(cases),
            "unscored": unscored, "labelled_turns": sum(c["required"] for c in cases),
            "summary": summary, "cases": sorted(cases, key=lambda r: r["case_id"]),
            "indexed": sum(len(r["indexed"]) for r in artifact["rows"]),
            "token_rejected": sum(len(r["token_rejected"]) for r in artifact["rows"]),
            "length_rejected": sum(r["length_rejected"] for r in artifact["rows"]),
            "windows": artifact["windows"], "metering": artifact["metering"],
            "embedding_calls": artifact["calls"],
            "embedding_input_tokens": artifact["input_tokens"],
            "build_p50_ms": percentile("build_ms", .5), "build_p95_ms": percentile("build_ms", .95),
            "search_p50_ms": percentile("search_ms", .5), "search_p95_ms": percentile("search_ms", .95),
            "qa_accuracy": None, "scope": "native candidate retrieval, no Reader or production change"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("run", "score"))
    for name in ("prepared", "model", "frozen", "data", "output"):
        parser.add_argument("--" + name, type=Path, required=name in ("prepared", "output"))
    parser.add_argument("--digest")
    args = parser.parse_args()
    result = (asyncio.run(run(args.prepared, args.model)) if args.command == "run"
              else score(args.prepared, args.frozen, args.digest, args.data))
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, allow_nan=False, sort_keys=True)
        stream.write("\n")
    print("TRACE_SHA", sha(args.output), flush=True)


if __name__ == "__main__":
    main()
