"""Fixed English development probe. No network, Reader, or answer labels.

PYTHONPATH=src:packages/local-models/src python examples/v8_e5_recall.py /path/to/model
The 16 prompts use one shared corpus. Each plugin gets at most eight hits.
Three policies share the same 1,024 estimated content tokens at two and three items.
"""
import argparse
import asyncio
import hashlib
import json
import math
import statistics
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter

from agent_memory import (
    AgentMemory, MemoryScope, PluginContext, PluginKind, PluginLoader, PluginResourceLimits,
)
from agent_memory.domain import MemoryEvent
from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from agent_memory.retrieval.adaptive import AdaptiveRetriever, RetrievalNeeds
from agent_memory.retrieval.guard import GovernedCandidate
from agent_memory.retrieval.sqlite_semantic import SQLiteSemanticIndex
from agent_memory.sqlite import SQLiteMemoryRepository
from agent_memory_local_models.e5 import E5SmallV2, SPEC

SCOPE = MemoryScope("synthetic", session_id="english")
ITEMS, TOKENS, DEPTH = 3, 1024, 8
GAP = "The archivist checked each page and filed a signed copy in the office. " * 16
DOCUMENTS = (
    "My automobile is painted emerald green.",
    "The dentist booked a checkup for next Tuesday.",
    "Our puppy eats salmon and rice.",
    "Grandma mailed a wool sweater for my birthday.",
    "The car color chart lists paint for model trains.",
    "My dental insurance covers emergencies only.",
    "Dog food prices increased in April.",
    "A present from my grandfather arrived last winter.",
    "Iris renewed her library card in May.",
    "Iris renewed her gym card in June.",
    "Omar ordered two red chairs for the studio.",
    "Omar returned two red chairs from the kitchen.",
    "Lakeview accepts bicycles on weekdays only.",
    "Lakeview accepts scooters every day.",
    "Nina's morning flight leaves from terminal seven.",
    "Nina's evening flight leaves from terminal three.",
    "Birch Hall admits visitors for free. " + GAP + "A reservation is required on Saturdays.",
    "The Atlas grant covers travel. " + GAP + "International tickets are excluded.",
    "Aster deliveries are scheduled for Monday. " + GAP + "Correction: all moved to Friday.",
    "Orchid repairs carry a warranty. " + GAP + "Water damage is not covered.",
    "The Elm workshop starts at noon.",
    "The Elm workshop meets in the courtyard.",
    "Luna adopted a kitten called Clover.",
    "Clover the kitten needs medicine at dusk.",
    "The Ridge hike was first set for Sunday.",
    "The Ridge hike has moved to Saturday.",
    "Jon sends parcels from Brighton.",
    "Jon uses express shipping for fragile parcels.",
)
QUESTIONS = (
    "Car color?", "Dental appointment date?", "Dog food ingredients?", "Grandmother's present?",
    "When did Iris renew her library card?", "What did Omar order for the studio?",
    "When does Lakeview allow bicycles?", "Which terminal for Nina's morning flight?",
    "Birch Hall admission and Saturday reservation?", "Does Atlas cover international travel?",
    "Aster deliveries original and corrected day?", "Orchid warranty and water damage?",
    "When and where is the Elm workshop?", "What pet did Luna adopt and when is its medicine due?",
    "Original and revised Ridge hike dates?", "Where and how does Jon ship fragile parcels?",
)
# Only the scorer consumes these ordinal references, after all executions.
REQUIRED = (
    (0,), (1,), (2,), (3,), (8,), (10,), (12,), (14,), (16,), (17,), (18,), (19,),
    (20, 21), (22, 23), (24, 25), (26, 27),
)
GROUPS = ("disjoint_terms", "hard_negative", "cross_window", "multi_event")


def deployment(model_dir):
    binding = ModelBinding(
        task="embedding", endpoint="local", adapter_id="e5", adapter=E5SmallV2(model_dir),
        max_batch=8, context_tokens=4096, max_output_tokens=0, count_mode="exact",
    )
    request = RouteRequest(
        task="embedding", endpoint="local", authorized_ids={"e5"}, batch_size=8,
        input_tokens=4096, output_tokens=0, min_count_mode="exact",
    )

    async def authorize(selected, route, args):
        return selected is binding and route == request and all(
            text.startswith(("passage: ", "query: ")) for text in args[0]
        )

    runtime = ModelRuntime(ModelRouter([binding]), authorize=authorize,
                           count_input=lambda b, args: b.adapter.count_tokens(args[0]))
    return runtime, binding.adapter.count_rendered_tokens, runtime.bind_semantic(
        request, SPEC, query_prefix="query: ", document_prefix="passage: "
    )


class Corpus:
    """Authority for this immutable, isolated fixture. Observe fused IDs before packing."""

    def __init__(self):
        self.documents = {f"m{i:02}": text for i, text in enumerate(DOCUMENTS)}
        self.pool = ()

    async def resolve(self, scope, candidates):
        for c in candidates:
            if (scope != SCOPE or self.documents.get(c.item.id) != c.item.text
                    or c.source_event_ids != (c.item.id,)):
                raise ValueError("candidate failed source verification")
        self.pool = tuple((c.item.id, dict(c.method_ranks)) for c in candidates)
        return tuple(GovernedCandidate(scope, c) for c in candidates)


PLUGINS = {
    "lexical": ("scoped-lexical",),
    "semantic": ("semantic-vector",),
    "hybrid": ("scoped-lexical", "semantic-vector"),
}


async def collect(db, plugins, corpus, mode, limit, counter):
    # Restrict the existing available route to the semantic plugin for this probe.
    selected = tuple(p for p in plugins if p.manifest.name in PLUGINS[mode])
    primary = "available" if mode == "semantic" else mode
    pipeline = AdaptiveRetriever(selected, corpus).as_recall_pipeline(
        needs=RetrievalNeeds(primary=primary)
    )
    results = []
    async with AgentMemory.local(db, scope=SCOPE, recall_pipeline=pipeline) as memory:
        for question in QUESTIONS:
            corpus.pool = ()
            start = perf_counter()
            bundle = await memory.recall(question, limit=limit, token_budget=TOKENS)
            elapsed = (perf_counter() - start) * 1000
            meta = bundle.retrieval_metadata
            if (meta["delivery_guard"]["status"] != "validated" or meta["adaptive_primary"] != primary
                    or meta["adaptive_plugins"] != PLUGINS[mode]
                    or len(bundle.relevant_memories) > limit or bundle.token_estimate > TOKENS
                    or meta["fusion_truncated"]):
                raise ValueError("invalid recall execution")
            citations = {c.memory_id: c.source_event_ids for c in bundle.citations}
            delivered = {m.id for m in bundle.relevant_memories
                         if m.text == corpus.documents.get(m.id) and citations.get(m.id) == (m.id,)}
            pool = dict(corpus.pool)
            if (len(delivered) != len(bundle.relevant_memories) or not delivered <= pool.keys()
                    or len(bundle.citations) != len(delivered) or set(citations) != delivered):
                raise ValueError("invalid whole-event delivery")
            payload = json.dumps({
                "question": question,
                "evidence": [{"id": m.id, "text": m.text, "sources": citations[m.id]}
                             for m in bundle.relevant_memories],
            }, separators=(",", ":"))
            results.append({
                "pool": set(pool), "top8": set(tuple(pool)[:DEPTH]), "ranks": pool,
                "delivered": delivered, "degraded": meta["degraded"],
                "ms": elapsed, "tokens": bundle.token_estimate, "rendered": counter(payload),
            })
    return results


def verify_channels(arms):
    for lexical, semantic, hybrid in zip(
        arms["lexical"], arms["semantic"], arms["hybrid"], strict=True
    ):
        expected = {}
        for method, row in (("lexical", lexical), ("semantic", semantic)):
            if len(row["ranks"]) > DEPTH:
                raise ValueError("channel over depth")
            for key, ranks in row["ranks"].items():
                if set(ranks) != {method}:
                    raise ValueError("mixed single channel")
                expected.setdefault(key, {}).update(ranks)
        if expected != hybrid["ranks"]:
            raise ValueError("hybrid channel IDs or ranks drifted")


def loss_trace(pairs):
    """Use fixture ordinals only. Consult required IDs after all deliveries."""
    losses = []
    for ordinal, (need, row) in enumerate(pairs, 1):
        if not need <= row["pool"] or need <= row["delivered"]:
            continue
        # Keep actual candidate order; the packer can reorder score ties.
        losses.append({
            "question": ordinal,
            "candidates": [
                {"event": key, "ranks": ranks, "required": key in need,
                 "delivered": key in row["delivered"]}
                for key, ranks in row["ranks"].items()
            ],
        })
    return losses


def score(arms):
    verify_channels(arms)
    required = [{f"m{i:02}" for i in ids} for ids in REQUIRED]
    summary, complete = {}, {}
    for mode, rows in arms.items():
        pairs = list(zip(required, rows, strict=True))
        stages = ("pool", "top8", "delivered")
        hits = {stage: [need <= row[stage] for need, row in pairs] for stage in stages}
        complete[mode] = hits["delivered"]
        ms = sorted(row["ms"] for row in rows)
        losses = loss_trace(pairs)
        summary[mode] = {
            "complete_questions": {k: sum(v) for k, v in hits.items()},
            "evidence_events": {k: sum(len(need & row[k]) for need, row in pairs) for k in stages},
            "delivered_by_group": {name: sum(hits["delivered"][4*i:4*i+4])
                                   for i, name in enumerate(GROUPS)},
            "delivered_events": sum(len(row["delivered"]) for row in rows),
            "extra_events": sum(len(row["delivered"] - need) for need, row in pairs),
            "pool_complete_delivery_incomplete": [loss["question"] for loss in losses],
            "loss_trace": losses,
            "rendered_json_e5_tokens": sum(row["rendered"] for row in rows),
            "degraded": sum(row["degraded"] for row in rows),
            "content_tokens_estimated": sum(row["tokens"] for row in rows),
            "recall_p50_ms": round(statistics.median(ms), 2),
            "recall_p95_ms": round(ms[math.ceil(.95 * len(ms)) - 1], 2),
        }
    comparisons = {}
    for baseline, target in (("lexical", "semantic"), ("lexical", "hybrid"), ("semantic", "hybrid")):
        paired = list(zip(complete[baseline], complete[target], strict=True))
        comparisons[f"{target}_vs_{baseline}"] = {
            "gained": [i for i, (a, b) in enumerate(paired, 1) if b and not a],
            "lost": [i for i, (a, b) in enumerate(paired, 1) if a and not b],
        }
    return {"arms": summary, "delivery_changes": comparisons}


async def run(db, model_dir):
    runtime, counter, encoder = deployment(model_dir)
    repo, corpus = SQLiteMemoryRepository(db), Corpus()
    await repo.initialize()
    index = SQLiteSemanticIndex(repo, SCOPE, encoder.vector_spec(), "g1", whole_events=True)
    await index.initialize()
    async with repo.unit_of_work() as uow:
        for i, (key, text) in enumerate(corpus.documents.items()):
            time = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=i)
            await uow.append_event(MemoryEvent(SCOPE, "agent.memory", text, id=key,
                                               occurred_at=time, ingested_at=time))
    start = perf_counter()
    for key, text in corpus.documents.items():
        await index.index_events({key: text}, encoder)
    build_ms = round((perf_counter() - start) * 1000, 2)
    build_calls = len(runtime.receipts)
    loader = PluginLoader(core_version="0.1.0")
    index.register_retrievers(loader, encoder)
    try:
        for name in ("scoped-lexical", "semantic-vector"):
            await loader.load(name, PluginKind.RETRIEVER, PluginContext(
                scope=SCOPE, resource_limits=PluginResourceLimits(max_candidates=DEPTH),
                request_id=name,
            ))
        trials, usage = {}, {}
        for limit in (ITEMS, 2):
            trials[limit], usage[limit] = {}, {}
            for mode in PLUGINS:
                before = len(runtime.receipts)
                trials[limit][mode] = await collect(db, loader.loaded, corpus, mode, limit, counter)
                calls = runtime.receipts[before:]
                if any(r.counted_input is None for r in calls):
                    raise ValueError("missing query token count")
                usage[limit][mode] = {
                    "query_calls": len(calls), "query_input_tokens": sum(r.counted_input for r in calls)
                }
    finally:
        await loader.close()
    receipts = runtime.receipts
    for mode in PLUGINS:
        for a, b in zip(trials[ITEMS][mode], trials[2][mode], strict=True):
            if a["ranks"] != b["ranks"]:
                raise ValueError("candidate ranks changed with item budget")
    reports = []
    for limit, arms in trials.items():
        report = score(arms)
        for mode, arm in report["arms"].items():
            arm.update(usage[limit][mode])
        reports.append({"items": limit, **report})
    return {
        "protocol": "synthetic-e5-recall/2", "model": SPEC.model,
        "embedding_version": encoder.vector_spec().embedding_version,
        "fixture_sha256": hashlib.sha256(json.dumps([DOCUMENTS, QUESTIONS, REQUIRED]).encode()).hexdigest(),
        "events": len(DOCUMENTS), "per_channel_limit": DEPTH, "tokens": TOKENS,
        "questions": len(QUESTIONS), "events_required": sum(map(len, REQUIRED)),
        "build_ms": build_ms, "reader_input_tokens": None, "answer_accuracy": None,
        "build_calls": build_calls, "query_calls": len(receipts) - build_calls,
        "failed_calls": sum(r.outcome != "completed" for r in receipts),
        "build_input_tokens": sum(r.counted_input or 0 for r in receipts[:build_calls]),
        "query_input_tokens": sum(r.counted_input or 0 for r in receipts[build_calls:]),
        "trials": reports,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model_dir", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        print(json.dumps(asyncio.run(run(Path(directory) / "events.db", args.model_dir)), indent=2))
