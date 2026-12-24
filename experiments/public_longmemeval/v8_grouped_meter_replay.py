"""Frozen development packet metering; no Reader generation, gold or new selector.

Compare the *same* attempted original spans under two complete renderers.
The HF tokenizer is a pinned diagnostic, not GGUF deployment certification.
"""
import asyncio
from collections import Counter
import json
from pathlib import Path
from statistics import median
import sys
import tempfile



def choose_observed_plan(packet, trace, attempts):
    """Keep the original chosen plan, or the actual blocked mandatory attempt."""
    if packet.citations:
        raw = packet.prompt
        if not raw or attempts.get(raw) != packet.input_tokens:
            raise ValueError("unobserved selected packet")
        return "selected", raw, packet.input_tokens
    if trace.get("mandatory_status") == "over_budget" and trace.get("mandatory_tokens") is not None:
        if not attempts:
            raise ValueError("unobserved mandatory packet")
        # A failed mandatory pack returns immediately; its count callback is last.
        raw = next(reversed(attempts))
        if attempts[raw] != trace["mandatory_tokens"]:
            raise ValueError("mandatory packet identity drift")
        return "mandatory_over_budget", raw, attempts[raw]
    return "unmeasured", None, None


def original_spans(raw, query, source, ids):
    data = json.loads(raw)
    if data["question"] != query["question"] or not data["evidence"]:
        raise ValueError("invalid original packet")
    spans = []
    for row in data["evidence"]:
        key, a, b = row["id"], row["start"], row["end"]
        if (key not in ids or type(a) is not int or type(b) is not int
                or not 0 <= a < b <= len(source[key].text)
                or source[key].text[a:b] != row["text"]):
            raise ValueError("original packet text drift")
        spans.append([key, a, b])
    return spans


async def pair(query, record, ids, count):
    from . import v8_native_e5_causal_qa as causal
    from .v8_reader_delivery import turns, seed, CANDIDATE_LIMITS
    from .v8_source_bound_reader import render_frozen_grouped
    from agent_memory import AgentMemory, MemoryScope
    from agent_memory.retrieval.premise_discovery import ranked_evidence

    if not ids:
        return {"plan": "empty_pool", "old": None, "grouped": None}
    source = turns(record)
    scope = MemoryScope("development", session_id=query["case_id"])
    question, date = query["question"], query["question_date"]
    trace, attempts = {}, {}

    def measure(raw):
        spans = original_spans(raw, query, source, ids)
        n = count(causal.packet_text(question, date, spans, source))
        if type(n) is not int or n <= 0 or (raw in attempts and attempts[raw] != n):
            raise ValueError("original meter drift")
        # Preserve *last* invocation even if the same packet was tried before.
        attempts.pop(raw, None)
        attempts[raw] = n
        return n

    with tempfile.TemporaryDirectory() as root:
        db = Path(root) / "read.db"
        pipeline = await seed(db, scope, question, [source[k] for k in ids])
        async with AgentMemory.local(db, scope=scope, recall_pipeline=pipeline,
                                     limits=CANDIDATE_LIMITS) as memory:
            bundle = await memory.recall(question)
            if {m.id: m.text for m in bundle.relevant_memories} != {
                    k: source[k].text for k in ids}:
                raise ValueError("native delivery pool drift")
            try:
                packet = ranked_evidence(question, bundle, count_input=measure,
                                         input_budget=256, item_limit=8, diagnostics=trace)
            except ValueError as exc:
                if str(exc) != "reserved control token in prompt":
                    raise
                return {"plan": "unsafe_input", "old": None, "grouped": None}
            kind, raw, old = choose_observed_plan(packet, trace, attempts)
            if raw is None:
                return {"plan": kind, "branch": trace.get("branch"),
                        "status": packet.status, "old": None, "grouped": None}
            spans = original_spans(raw, query, source, ids)
            if packet.citations and spans != [
                    [c.source_id, c.span.start, c.span.end] for c in packet.citations]:
                raise ValueError("original citation drift")
            # This is the same packet under a different renderer, not a new plan.
            grouped = count(render_frozen_grouped(query, record, ids, spans))
            if type(grouped) is not int or grouped <= 0:
                raise ValueError("grouped meter drift")
            return {"plan": kind, "branch": trace.get("branch"), "status": packet.status,
                    "old": old, "grouped": grouped, "spans": len(spans)}


def summarize(rows):
    measured = [r for r in rows if r["old"] is not None and r["grouped"] is not None]
    differences = [r["grouped"] - r["old"] for r in measured]
    return {"cases": len(rows), "measured": len(measured),
            "plans": dict(Counter(r["plan"] for r in rows)),
            "old_fits": sum(r["old"] <= 256 for r in measured),
            "grouped_fits": sum(r["grouped"] <= 256 for r in measured),
            "recovered_fit": sum(r["old"] > 256 >= r["grouped"] for r in measured),
            "lost_fit": sum(r["grouped"] > 256 >= r["old"] for r in measured),
            "median_delta": median(differences) if differences else None,
            "old_tokens": sum(r["old"] for r in measured),
            "grouped_tokens": sum(r["grouped"] for r in measured),
            "reader_model_calls": 0}


async def main(prepared, candidate_file, digest, tokenizer_file):
    from tokenizers import Tokenizer
    from . import v8_native_e5_causal_qa as causal
    from .v8_budget_audit import pools

    prepared, candidate_file = Path(prepared), Path(candidate_file)
    artifact, cases = causal.validate_retrieval(prepared, candidate_file, digest)
    pool_digest = pools(prepared, artifact)
    tokenizer = Tokenizer.from_file(tokenizer_file)

    def count(text):
        return len(tokenizer.encode(text, add_special_tokens=False).ids)

    rows = {arm: [] for arm in causal.ARMS}
    for (query, record), candidate in zip(cases, artifact["rows"], strict=True):
        for arm in causal.ARMS:
            if arm == "no_memory":
                n = count(causal.render(query["question"], query["question_date"], [],
                                        no_memory=True))
                item = {"plan": "no_memory_control", "old": n, "grouped": n}
            else:
                item = await pair(query, record, candidate["arms"]["8"][arm], count)
            rows[arm].append(item)
            print("PAIR_METER", json.dumps({"case_id": query["case_id"], "arm": arm, **item}),
                  flush=True)
    if any(len(arm_rows) != 50 for arm_rows in rows.values()):
        raise ValueError("incomplete paired cohort")
    if pools(prepared, artifact) != pool_digest:
        raise ValueError("ordered pool drift")
    print("PAIR_METER_SUMMARY", json.dumps({"ordered_pool_sha256": pool_digest,
          "candidate_file_sha256": digest, "meter": "pinned-hf-not-gguf",
          "arms": {arm: summarize(arm_rows) for arm, arm_rows in rows.items()}}), flush=True)


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
