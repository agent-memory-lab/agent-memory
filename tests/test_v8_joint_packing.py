"""Opt-in event coverage on SQLite, including post-selection revocation."""

import asyncio
from datetime import timedelta

import pytest
from test_adaptive_retrieval import SCOPE
from test_governed_recall_integration import NOW, TrustedResolver

from agent_memory import AgentMemory, PluginContext, PluginKind, PluginLoader, PluginResourceLimits
from agent_memory.domain import MemoryItem, MemoryKind, MemoryQuery
from agent_memory.retrieval.adaptive import AdaptiveRetriever, RetrievalNeeds
from agent_memory.retrieval.bundle import BundleBudget, pack_memory_bundle
from agent_memory.retrieval.diversity import DiversityBudget
from agent_memory.retrieval.fusion import FusedCandidate
from agent_memory.retrieval.joint_packing import JointFocus
from agent_memory.retrieval.packing import ordered_bundle_evidence
from agent_memory.retrieval.retriever_plugin import register_sqlite_lexical_retriever
from agent_memory.sqlite import SQLiteMemoryRepository


def candidate(i, text, score, **metadata):
    item = MemoryItem(str(i), MemoryKind.EVENT, text, score, NOW + timedelta(seconds=i),
                      {"source_event_ids": (str(i),), **metadata})
    return FusedCandidate(item, score, (item.id,), (("lexical", 1),), ("lexical",))


def test_opt_in_reserves_a_rare_event_and_keeps_source_order_proofs_and_scores():
    focus = JointFocus((("rail", "train"), ("hotel",)))
    pool = (candidate(1, "Hotel except Sundays.", .3),
            candidate(2, "Train", .9), candidate(3, "Rail timetable", .8))
    limits = BundleBudget(max_items=2)
    default = pack_memory_bundle(SCOPE, pool, budget=limits).bundle
    assert [i.id for i in default.relevant_memories] == ["2", "3"]
    assert focus.missing_from(default) == (1,)
    assert "joint_packing" not in default.retrieval_metadata
    bundle = pack_memory_bundle(SCOPE, pool, budget=limits, joint_focus=focus).bundle
    assert [(i.id, i.score) for i in ordered_bundle_evidence(bundle)] == [("1", .3), ("2", .9)]
    assert [c.memory_id for c in bundle.citations] == ["1", "2"]
    assert not focus.missing_from(bundle)


def test_focus_respects_character_token_and_diversity_limits_and_literal_text():
    focus = JointFocus((("car",), ("例外",), ("café",)))
    pool = (candidate(0, "carpet cafe\u0301", .6), candidate(1, "例外", .7),
            candidate(2, "car", .4, excerpt=True), candidate(3, "car " + "x"*300, .9))
    packed = pack_memory_bundle(
        SCOPE, pool, budget=BundleBudget(max_tokens=64, max_characters=14),
        diversity_budget=DiversityBudget(max_per_kind={MemoryKind.EVENT: 2}), joint_focus=focus,
    )
    assert [i.id for i in packed.bundle.relevant_memories] == ["0", "1"]
    assert packed.trace.character_count <= 14 and packed.bundle.token_estimate <= 64
    assert focus.missing_from(packed.bundle) == (0,)
    excerpt = pack_memory_bundle(SCOPE, (pool[2],), joint_focus=focus).bundle
    assert focus.missing_from(excerpt) == (0, 1, 2)


@pytest.mark.parametrize("groups", [(), ("x",), (("",),), (("a",), (" A ",)),
                                    (("x"*129,),), tuple((str(i),) for i in range(17))])
def test_focus_is_bounded(groups):
    with pytest.raises(ValueError):
        JointFocus(groups)


def test_joint_focus_on_real_recall_keeps_native_guard_and_historical_bypass(tmp_path):
    async def run():
        path = tmp_path / "joint.db"
        loader = PluginLoader(core_version="0.1.0")
        register_sqlite_lexical_retriever(loader, SQLiteMemoryRepository(path))
        focus = JointFocus((("train",), ("hotel",)))
        lookups = []

        def select(query):
            lookups.append(query.text)
            return RetrievalNeeds(primary="lexical", joint_focus=focus)

        try:
            await loader.load("scoped-lexical", PluginKind.RETRIEVER, PluginContext(
                scope=SCOPE, resource_limits=PluginResourceLimits(), request_id="joint",
            ))
            router = AdaptiveRetriever(loader.loaded, TrustedResolver())
            pipeline = router.as_recall_pipeline(select_needs=select)
            async with AgentMemory.local(path, scope=SCOPE, recall_pipeline=pipeline) as memory:
                first = await memory.observe("Hotel unavailable except Sundays.")
                second = await memory.observe("Train.")
                await memory.observe("Train schedule for next week.")
                text = "hotel train"
                answer = await memory.recall(text, limit=2)
                assert [i.id for i in answer.relevant_memories] == [first.event_id, second.event_id]
                assert answer.retrieval_metadata["joint_packing"] == "event-focus/1"
                assert answer.retrieval_metadata["coverage"] == "partial"
                assert answer.retrieval_metadata["world_negative"] is False
                assert answer.retrieval_metadata["delivery_guard"]["status"] == "validated"
                assert not focus.missing_from(answer)
                await memory.recall(text, known_at=NOW)
                assert lookups == [text]
                # Simulate a source disappearing between selection and the last guard.
                query = MemoryQuery(SCOPE, text, limit=2)
                selected = await pipeline.retrieve(query, ())
                await memory.forget(memory_ids=[first.event_id], erase=True)
                delivered = await memory._provider.guard_pipeline_delivery(query, selected)
                assert focus.missing_from(delivered) == (1,)
                assert all(c.memory_id != first.event_id for c in delivered.citations)
                assert all(p["memory_id"] != first.event_id
                           for p in delivered.retrieval_metadata["citation_spans"])
        finally:
            await loader.close()

    asyncio.run(run())
