from dataclasses import replace

import pytest

from test_v8_joint_packing import candidate, SCOPE
from agent_memory.retrieval.bundle import BundleBudget, pack_memory_bundle
from agent_memory.retrieval.joint_packing import JointFocus


def hit(i, text, method="lexical", rank=None):
    return replace(candidate(i, text, 1 / i), method_ranks=((method, rank or i),))


def packed(rows, focus, slots=5):
    return pack_memory_bundle(SCOPE, tuple(rows), joint_focus=focus,
                              budget=BundleBudget(max_items=slots)).bundle


def test_no_backfill_after_full_cover_and_keep_semantic_winner():
    pool = [hit(1, "park"), hit(2, "park on the north side"),
            hit(3, "garden", "semantic", 1), hit(4, "museum")]
    focus = JointFocus((("park",), ("museum",)), compact=True)
    result = packed(pool, focus)
    assert [x.id for x in result.relevant_memories] == ["1", "3", "4"]
    assert result.retrieval_metadata["joint_pruned"] == 1
    assert len(packed(pool, replace(focus, compact=False)).citations) == 4


@pytest.mark.parametrize("modifier", ["except Sundays", "not Monday", "changed since May",
                                      "Correction: Wednesday", "更正为周三"])
def test_preserve_qualified_event(modifier):
    pool = [hit(1, "park"), hit(2, "park map"), hit(3, "park " + modifier)]
    result = packed(pool, JointFocus((("park",),), compact=True))
    assert [x.id for x in result.relevant_memories] == ["1", "3"]


def test_missing_explicit_condition_or_unmatched_query_never_stops():
    pool = [hit(1, "lake"), hit(2, "river")]
    for focus in (JointFocus((("river",), ("sea",)), compact=True),
                  JointFocus.from_query("forest"), JointFocus.from_query("???")):
        assert len(packed(pool, focus).citations) == 2
    assert JointFocus.from_query(" ".join("term" + str(i) for i in range(13))) is None


def test_automatic_pressure_preserves_winners_and_stops_without_refill():
    pool = [hit(1, "park"), hit(2, "trail", "semantic", 1), hit(3, "noise " * 450)]
    focus = JointFocus.from_query("park")
    result = packed(pool, focus, slots=3)
    assert [m.id for m in result.relevant_memories] == ["1", "2"]
    assert result.retrieval_metadata["joint_pruned"] == 1
    assert len(packed(pool[:2], focus, slots=3).citations) == 2


def test_live_alias_update_ambiguity_and_revocation():
    import asyncio
    from agent_memory.consolidation.entity_aliases import AliasEvidence, LiveAliasResolver
    from agent_memory.retrieval.entity import EntityReference
    from agent_memory.domain import MemoryScope

    one = EntityReference("team", "north")
    two = EntityReference("team", "other")
    rows = [AliasEvidence(SCOPE, "a", one, "星河"), AliasEvidence(SCOPE, "b", two, "星河")]

    async def lookup(text, scope):
        return tuple(rows)

    resolver = LiveAliasResolver(SCOPE, lookup)
    assert not asyncio.run(resolver.resolve("星河的进展", SCOPE))
    rows.pop()
    assert asyncio.run(resolver.resolve("星河的进展", SCOPE)) == (one,)
    rows.clear()
    assert not asyncio.run(resolver.resolve("星河的进展", SCOPE))
    rows.append(AliasEvidence(MemoryScope("other"), "c", one, "星河"))
    with pytest.raises(ValueError):
        asyncio.run(resolver.resolve("星河", SCOPE))


def test_automatic_index_failure_exposes_committed_receipt_and_retries(tmp_path):
    import asyncio
    from agent_memory import AgentMemory
    from agent_memory.retrieval.sqlite_semantic import IndexingFailed
    from test_v8_sqlite_semantic import setup, Encoder, SCOPE as scope

    class Broken(Encoder):
        async def embed(self, texts):
            raise TimeoutError

    async def run():
        path = tmp_path / "index.db"
        index, _ = await setup(path)
        async with AgentMemory.local(path, scope=scope) as memory:
            with pytest.raises(IndexingFailed) as exc:
                await index.observe(memory, "example", Broken(), idempotency_key="retry")
            receipt = await index.observe(memory, "example", Encoder(), idempotency_key="retry")
            assert receipt.event_id == exc.value.receipt.event_id
            assert (await index.search((0, 1), scope, limit=1))[0].item.id == receipt.event_id
            await memory.forget(memory_ids=[receipt.event_id], erase=True)
            assert not await index.search((0, 1), scope, limit=1)
    asyncio.run(run())


def test_decomposition_accepts_only_anchored_hints_and_never_retries():
    import asyncio
    from agent_memory.retrieval.requirements_focus import decompose_query
    from agent_memory.retrieval.evidence_research_contracts import CallAllowance, ReaderAssessment

    calls = []
    answers = iter(['[{"quote":"car","aliases":["automobile"]}]',
                    '[{"quote":"unrelated","aliases":[]}]'])

    async def reader(question, records, allowance):
        calls.append(records)
        return ReaderAssessment(answer=next(answers), model_calls=1)

    budget = CallAllowance("request", 128, 48, 1, 1000)
    focus = asyncio.run(decompose_query("my car", reader, budget))
    assert focus.groups == (("car", "automobile"),)
    assert asyncio.run(decompose_query("my car", reader, budget)).automatic
    assert calls == [(), ()]
