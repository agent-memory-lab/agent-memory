"""Measure actual pre-dispatch planning and one bound MiniLM Reader per arm.

The counter is scoped to one immutable bundle, one query, one exact tokenizer
and a single 512-token Reader binding. The budget limits affect acceptance
only. Source rechecks and the Reader's independent recount still run on send.
"""
import asyncio
from collections import Counter
import json
from pathlib import Path
import sys
import tempfile
from time import perf_counter

from . import v8_reader_delivery as src
from .v8_adaptive_handoff import choose_plan
from .v8_native_handoff_probe import dispatch

BASE = "762f76874af076a2b31bc13182a52f286204ac5c4492af3735930cb06d7ac02c"
POLICIES = ("fixed512", "adaptive", "memoized")


def select(bundle, question, counter, policy):
    cache, packets = {}, {}
    hits = 0

    def counted(prompt):
        nonlocal hits
        if policy != "memoized":
            return counter(prompt)
        if prompt in cache:
            hits += 1
        else:
            cache[prompt] = counter(prompt)
        return cache[prompt]

    def plan(budget):
        diagnostics = {}
        packet = src.ranked_evidence(question, bundle, count_input=counted,
                                     input_budget=budget, item_limit=src.DEPTH,
                                     diagnostics=diagnostics)
        packets[budget] = packet
        return dict(status=packet.status, spans=src.coordinates(packet.citations),
                    rendered_tokens=packet.input_tokens or 0, diagnostics=diagnostics)

    if policy == "fixed512":
        plan(512)
        budget, reason = 512, "fixed"
    else:
        _, reason = choose_plan(plan(384), lambda: plan(512))
        budget = 512 if reason == "expanded" else 384
    cache.clear()
    return packets[budget], dict(budget=budget, reason=reason, hits=hits)


async def measure(db, q, corpus, reader, sent, audit, i):
    question = q["question"]
    candidates = src.ranked(question, corpus)
    scope = src.MemoryScope("development", session_id=q["case_id"])
    pipeline = await src.seed(db, scope, question, candidates)
    counter = reader.evidence_counter(src.MemoryQuery(scope, question), 512)
    observed = {}
    async with src.AgentMemory.local(db, scope=scope, recall_pipeline=pipeline,
                                     limits=src.CANDIDATE_LIMITS) as memory:
        # Rotate order across cases. No prior results or labels enter the policy.
        for policy in POLICIES[i % 3:] + POLICIES[:i % 3]:
            start = perf_counter()
            bundle = await memory.recall(question)
            pool = {m.id: m.text for m in bundle.relevant_memories}
            if list(pool.items()) != [(r.source_id, r.text) for r in candidates
                                      if len(r.text) <= src.MAX_SOURCE_WINDOW_CHARS]:
                raise ValueError("unexpected frozen candidates")
            begin_plan = perf_counter()
            packet, detail = select(bundle, question, counter, policy)
            planning = perf_counter() - begin_plan
            receipt = await dispatch(memory, reader, sent, audit, question, packet, pool)
            observed[policy] = dict(total_ms=round((perf_counter() - start) * 1000, 3),
                                    plan_ms=round(planning * 1000, 3), **detail, result=receipt)
    return dict(case_id=q["case_id"], observed=observed)


async def run(root):
    sent, audit = [], []
    reader = src.offline_span_reader(root / "selector", sent, audit.append)
    data = json.loads((root / "blind.json").read_bytes())
    if data["dataset"] != src.DATASET_SHA256 or len(data["rows"]) != 50:
        raise ValueError("bad cohort")
    output = []
    with tempfile.TemporaryDirectory() as work:
        for i, row in enumerate(data["rows"]):
            output.append(await measure(Path(work) / f"{i}.db", row["query"], row["corpus"],
                                        reader, sent, audit, i))
    src.dev.write_new(root / "timing.json", dict(rows=output, model=src.SPANQA_REVISION,
                                                blind_sha256=src.sha(root / "blind.json")))


def verify(root, digest):
    prior, current = root / "native-plans.json", root / "timing.json"
    if src.sha(prior) != BASE or src.sha(current) != digest:
        raise ValueError("unexpected experiment")
    a, b = [json.loads(p.read_bytes()) for p in (prior, current)]
    if (a["model"] != b["model"] or a["blind_sha256"] != b["blind_sha256"]
            or len(b["rows"]) != 50):
        raise ValueError("input drift")
    totals = {p: Counter() for p in POLICIES}
    for ref, row in zip(a["rows"], b["rows"], strict=True):
        if ref["case_id"] != row["case_id"]:
            raise ValueError("cohort drift")
        role = ref["arms"]["role"]
        for policy in POLICIES:
            observation = row["observed"][policy]
            expected = "512" if policy == "fixed512" else role["decisions"]["adaptive384"]["plan"]
            base = role["results"][expected]
            result = observation["result"]
            if str(observation["budget"]) != expected or any(
                    result[k] != base[k] for k in base if k != "dispatch_ms"):
                raise ValueError("planning or Reader output drift")
            totals[policy].update(calls=result["calls"], input=result["input"],
                                  total_ms=observation["total_ms"], hits=observation["hits"],
                                  plan_ms=observation["plan_ms"])
    print(json.dumps(totals, sort_keys=True))


if __name__ == "__main__":
    path = Path(sys.argv[2])
    if sys.argv[1] == "run":
        asyncio.run(run(path))
    elif sys.argv[1] == "verify":
        verify(path, sys.argv[3])
    else:
        raise ValueError("unknown stage")
