"""A query outside the lexical vocabulary must not request a list of memories."""

import asyncio
from dataclasses import replace

import pytest

from agent_memory import MemoryBlock, MemoryEvent, MemoryQuery, MemoryScope, build_local_kernel
from agent_memory.domain import ScopeLevel
from agent_memory.retrieval.fact_lookup import FactGroup
from test_atom_admission import POLICY, SELF, at, atom, source, store  # noqa: F401
from test_registered_fact_lookup import configured

SCOPE = MemoryScope("lexical", user_id="alice", session_id="one")


def test_unparsed_query_is_not_a_browse_or_a_block_lookup(tmp_path):
    async def run():
        kernel = build_local_kernel(tmp_path / "memory.db", require_delivery_guard=True)
        await kernel.initialize()
        try:
            event = MemoryEvent(SCOPE, "message", "Orchid 42 预算")
            await kernel.ingest_event(event)
            block = await kernel.write_block(MemoryBlock(SCOPE, "notes", "Orchid", (event.id,)))
            repo = kernel._repository
            for text in ("ねこ", "고양이", "Кошка", "🙂", "  ???  "):
                query = MemoryQuery(SCOPE, text, include_current_state=False)
                assert not repo.load_indexed_event_evidence(SCOPE, text, limit=1)
                assert not await kernel.search_blocks(SCOPE, text)
                assert not await repo.search(query, 8)
                bundle = await kernel.retrieve(query)
                assert not bundle.relevant_memories and not bundle.citations
                assert bundle.retrieval_metadata["candidate_count"] == 0
            for text in ("", "   ", "预算", "ねこ Orchid", "42"):
                assert repo.load_indexed_event_evidence(SCOPE, text, limit=1)
            assert repo.load_recent_event_evidence(SCOPE, limit=1)
            assert await kernel.search_blocks(SCOPE, "") == (block,)
        finally:
            await kernel.close()

    asyncio.run(run())


@pytest.mark.parametrize("historical", [False, True])
def test_unparsed_query_keeps_requested_state_and_registered_facts_separate(store, historical):
    async def run():
        async with store() as (engine, _, scope, clock):
            kernel = configured(
                engine.repository, {"だれ？": FactGroup(ScopeLevel.SESSION, claim_key="owner")},
                require_delivery_guard=True,
            )
            await kernel.ingest_event(replace(source(scope, "Alice"), metadata={
                "claims": [{"key": "owner", "value": "Alice", "text": "Alice"}],
            }))
            await engine.admit(source(scope), [atom()], authority=SELF, policy=POLICY)
            clock[0] = at(3)
            cutoff = at(2) if historical else None
            query = MemoryQuery(
                scope, "ねこ", include_current_state=False, valid_at=cutoff, known_at=cutoff,
            )
            for text in ("Alice", "   "):
                matches = await engine.repository.search(replace(query, text=text), 5)
                assert any(item.text == "Alice" for item in matches)
            assert not await engine.repository.search(query, 5)
            result = await kernel.retrieve(query)
            assert not result.citations and not result.relevant_memories
            assert result.retrieval_metadata["candidate_count"] == 0
            state = await kernel.retrieve(replace(query, include_current_state=True, request_id="state"))
            assert {c.value for c in state.current_state} == {"Alice", "Hangzhou"}
            assert not state.relevant_memories and state.retrieval_metadata["candidate_count"] == 0
            fact = await kernel.retrieve(replace(query, text="だれ？", request_id="point"))
            assert [item.text for item in fact.relevant_memories] == ["Alice"]
            assert fact.citations

    asyncio.run(run())
