"""Reconstruct native E5 dispatch input counts without model inference.

The first development run retained only the final 128 runtime receipts.
A tokenizer-only plan can independently check that tail and calculate the
expected full serial workload. This does not turn planned counts into actual
receipts; require a successful replay and matching source/window totals.
"""
import argparse
from collections import Counter, deque
import json
from pathlib import Path

from agent_memory_local_models.e5 import E5SmallV2, TOKENIZER_SHA256
from .public_retrieval import sha
from .v8_candidate_depth import freeze, _read_selected
from .v8_native_e5_depth import sources, batches, windows, MAX_CHARS, MAX_WINDOWS


def tokenizer_adapter(path):
    if sha(path) != TOKENIZER_SHA256:
        raise ValueError("unexpected E5 tokenizer")
    from tokenizers import Tokenizer
    # The native count-only path needs no ONNX model or inference session.
    adapter = E5SmallV2.__new__(E5SmallV2)
    adapter._tokenizer = Tokenizer.from_str(path.read_text(encoding="utf-8"))
    adapter._tokenizer.no_truncation()
    adapter._tokenizer.no_padding()
    return adapter


def plan_case(record, query, adapter):
    entries, rejected, length_rejected = [], 0, 0
    for key, (text, _) in sources(record).items():
        if len(text) > MAX_CHARS:
            length_rejected += 1
            continue
        parts = tuple(windows(text))
        try:
            adapter.count_tokens(tuple("passage: " + p for p in parts))
        except ValueError:
            rejected += 1
            continue
        entries.append((key, text, len(parts)))
    counted = []
    for batch in batches(entries):
        counted.append(adapter.count_tokens(tuple(
            "passage: " + p for text in batch.values() for p in windows(text))))
    counted.append(adapter.count_tokens(("query: " + query["question"],)))
    return (counted, {"indexed": len(entries), "token_rejected": rejected,
                      "length_rejected": length_rejected,
                      "windows": sum(n for _, _, n in entries)})


def run(prepared, tokenizer):
    blind = freeze(prepared)
    selected = {row["case_id"] for row in blind["rows"]}
    records = _read_selected(prepared / "corpus.jsonl", selected)
    queries = _read_selected(prepared / "queries.jsonl", selected)
    adapter = tokenizer_adapter(tokenizer)
    counts, tail = Counter(), deque(maxlen=128)
    for row in blind["rows"]:
        key = row["case_id"]
        tokens, stats = plan_case(records.pop(key), queries.pop(key), adapter)
        counts.update(stats)
        counts.update(planned_calls=len(tokens), planned_input_tokens=sum(tokens))
        tail.extend(tokens)
        if counts["windows"] > MAX_WINDOWS:
            raise ValueError("global window reservation exceeded")
    return {"schema": "v8-native-e5-usage-plan/1", "inputs": blind["inputs"],
            **dict(counts), "tail_calls": len(tail), "tail_input_tokens": sum(tail),
            "cases": len(blind["rows"]), "actual_model_inferences": 0,
            "scope": "deterministic native tokenizer plan; not actual receipt or QA evidence"}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--prepared", type=Path, required=True)
    p.add_argument("--tokenizer", type=Path, required=True)
    a = p.parse_args()
    print("E5_USAGE_PLAN", json.dumps(run(a.prepared, a.tokenizer), sort_keys=True))
