"""Blind SQLite replay for #71 + the pinned native QA harness, no generation.

Only the 50 development queries are selected. Print aggregate counters and a
digest of interval coordinates. Never export prompts or raw conversation text.
"""
import argparse
import asyncio
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import tempfile

from .v8_fragment_packet import Source
from .v8_locked_refill import reprice_native


async def run(prepared, tokenizer, *, novel_only=False):
    from agent_memory import AgentMemory, MemoryScope
    from tokenizers import Tokenizer
    from . import v8_native_e5_causal_qa as causal
    from .public_retrieval import sha
    from .v8_candidate_depth import pools, ranked_turns
    from .v8_reader_delivery import CANDIDATE_LIMITS, seed, turns

    if (prepared / "gold.evaluator-only.jsonl").exists() or (prepared / "split.json").exists():
        raise ValueError("blind projection required")
    if sha(tokenizer) != "5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42":
        raise ValueError("unexpected tokenizer")
    codec = Tokenizer.from_file(str(tokenizer))

    def count(text):
        return len(codec.encode(text, add_special_tokens=False).ids)

    totals, coordinates = Counter(), []
    _, cases = causal.inputs(prepared)
    for query, record in cases:
        question, case = query["question"], query["case_id"]
        ids = pools(ranked_turns(question, record), 8)["strict"]
        source = turns(record)
        live = {}
        for session in record["sessions"]:
            for i, item in enumerate(session["turns"]):
                key = f"{session['source_id']}.t{i:04d}"
                if key in ids:
                    text = source[key].text
                    live[key] = Source(sha256(text.encode()).hexdigest(),
                                       session["occurred_at"], item["role"], text)
        scope = MemoryScope("development", session_id=case)
        pair = (None, None)
        if ids:
            with tempfile.TemporaryDirectory() as root:
                db = Path(root) / "read.db"
                pipeline = await seed(db, scope, question, [source[k] for k in ids])
                async with AgentMemory.local(db, scope=scope, recall_pipeline=pipeline,
                                             limits=CANDIDATE_LIMITS) as memory:
                    pair = reprice_native(question, query["question_date"],
                                          await memory.recall(question), {k: live[k] for k in ids},
                                          causal.render, count, novel_only=novel_only, count_text=count)
        row = {"case_id": case}
        for name, plan in zip(("fixed", "refill"), pair, strict=True):
            if plan is None:
                totals[name + "_no_plan"] += 1
                continue
            totals[name + "_" + plan.status] += 1
            if plan.status == "fit":
                totals[name + "_eligible_tokens"] += plan.tokens
            elif plan.status == "over_budget":
                if plan.prompt or plan.refs or plan.blocked_text_tokens is None:
                    raise ValueError("invalid blocked plan")
                if plan.blocked_text_tokens > 256:
                    totals[name + "_text_alone_over_budget"] += 1
            row[name] = (plan.tokens, [(f.source, f.start, f.end) for f in plan.refs])
        if pair[0] and pair[1].refs[:len(pair[0].refs)] != pair[0].refs:
            raise ValueError("refill displaced a locked interval")
        coordinates.append(row)
    payload = json.dumps(coordinates, sort_keys=True, separators=(",", ":")).encode()
    return dict(cases=len(coordinates), totals=dict(totals), novel_only=novel_only,
                coordinates_sha256=sha256(payload).hexdigest(), model_calls=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prepared", type=Path)
    parser.add_argument("tokenizer", type=Path)
    parser.add_argument("--novel-only", action="store_true")
    print(json.dumps(asyncio.run(run(**vars(parser.parse_args()))), sort_keys=True))
