"""Controlled task families over live SQLite. No public benchmark labels."""
import asyncio
from datetime import UTC, datetime
from hashlib import sha256

import pytest

from agent_memory import AgentMemory, MemoryScope
from experiments.public_longmemeval.v8_native_skill import capture_native
from experiments.public_longmemeval.v8_policy_replay import Cohort
from experiments.public_longmemeval.v8_skill_replay import distill


def pin(key):
    return sha256(key.encode()).hexdigest()


async def trace(root, family, query, field, row, *, train=False, tenant="sandbox"):
    scope = MemoryScope(tenant, user_id=family, session_id="one")
    cohort = Cohort(family, family, "old" if train else "new",
                    datetime(2026, 1 if train else 2, 1, tzinfo=UTC))
    async with AgentMemory.local(root / (family + ".db"), scope=scope) as memory:
        await memory.remember(query + " briefing.")
        if row:
            await memory.remember(row)
        return await capture_native(memory, cohort, family, query=query, field=field,
                                    training_revision=pin(family) if train else None)


def test_native_recovery_shadow_transfer_and_withdrawal(tmp_path):
    async def run():
        a = await trace(tmp_path, "travel", "itinerary", "platform", "platform = Alpha", train=True)
        b = await trace(tmp_path, "library", "checkout", "shelf", "shelf = North", train=True)
        assert a.searches == b.searches == 2 and a.trial.succeeded and b.trial.succeeded
        assert "Alpha" not in repr(a) and "North" not in repr(b)
        pins = frozenset((pin("travel"), pin("library")))
        skill = distill((a.trial, b.trial), target_tool="new", authorized=pins)
        for family, query, field, row, expected in (
            ("shipping", "dispatch", "dock", "dock = East", True),
            ("events", "conference", "room", "room = Blue", True),
            ("missing", "invoice", "currency", None, False),
        ):
            observed = await trace(tmp_path, family, query, field, row)
            assert observed.searches == 2 and observed.recovered is expected
            assert observed.trial is None
            assert skill.choose(observed.observation, enabled_sha256=skill.fingerprint,
                                authorized=pins) == "followup"
            assert skill.choose(observed.observation, enabled_sha256=skill.fingerprint,
                                authorized=frozenset({pin("travel")})) == "stop"
        direct = await trace(tmp_path, "local", "aisle", "aisle", "aisle = Red")
        assert direct.searches == 1 and direct.recovered
        foreign = await trace(tmp_path, "music", "concert", "stage", "stage = Green", tenant="other")
        for item in (direct, foreign):
            assert skill.choose(item.observation, enabled_sha256=skill.fingerprint,
                                authorized=pins) == "stop"
        bad = await trace(tmp_path, "unknown", "workshop", "time", None, train=True)
        assert not bad.trial.succeeded
        assert not distill((a.trial, b.trial, bad.trial), target_tool="new",
                           authorized=pins | {pin("unknown")}).rules
    asyncio.run(run())


def test_native_trace_rejects_foreign_cohort(tmp_path):
    async def run():
        scope = MemoryScope("sandbox", user_id="one", session_id="one")
        async with AgentMemory.local(tmp_path / "scope.db", scope=scope) as memory:
            other = Cohort("two", "transfer", "new", datetime(2026, 2, 1, tzinfo=UTC))
            with pytest.raises(ValueError, match="cohort"):
                await capture_native(memory, other, "test", query="dispatch", field="dock")
    asyncio.run(run())


def test_later_hits_never_change_the_decision_prefix(tmp_path):
    async def run():
        scope = MemoryScope("sandbox", user_id="one", session_id="one")
        cohort = Cohort("one", "transfer", "new", datetime(2026, 2, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / "frozen.db", scope=scope) as memory:
            await memory.remember("Dispatch briefing.")
            before = await capture_native(memory, cohort, "same", query="dispatch", field="dock")
            await memory.remember("dock = East")
            after = await capture_native(memory, cohort, "same", query="dispatch", field="dock")
            assert not before.recovered and after.recovered
            assert before.observation == after.observation
            assert before.trial is after.trial is None
    asyncio.run(run())


def test_erased_before_final_delivery_is_not_training_data(tmp_path, monkeypatch):
    from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend

    async def run():
        scope = MemoryScope("sandbox", user_id="one", session_id="one")
        cohort = Cohort("one", "transfer", "new", datetime(2026, 2, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / "erase.db", scope=scope) as memory:
            await memory.remember("Dispatch briefing.")
            detail = await memory.remember("dock = East")
            finalize = SQLiteResearchBackend.finalize
            guards = []

            async def erase(self, contract, bundles, receipts, allowance):
                guards.append(len(bundles))
                if len(guards) == 3:
                    await memory.forget(memory_ids=(detail.event_id,), erase=True)
                return await finalize(self, contract, bundles, receipts, allowance)

            monkeypatch.setattr(SQLiteResearchBackend, "finalize", erase)
            with pytest.raises(ValueError, match="evidence_changed_before_delivery"):
                await capture_native(memory, cohort, "case", query="dispatch", field="dock",
                                     training_revision=pin("approved"))
            assert guards == [1, 2, 2]
    asyncio.run(run())


def test_empty_followup_cannot_learn_a_veto_after_source_erasure(tmp_path, monkeypatch):
    from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend

    async def run():
        scope = MemoryScope("sandbox", user_id="one", session_id="one")
        cohort = Cohort("one", "transfer", "new", datetime(2026, 2, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / "stale.db", scope=scope) as memory:
            initial = await memory.remember("Dispatch briefing.")
            search = SQLiteResearchBackend.search

            async def erase(self, contract, requirement, route, allowance):
                result = await search(self, contract, requirement, route, allowance)
                if requirement:
                    await memory.forget(memory_ids=(initial.event_id,), erase=True)
                return result

            monkeypatch.setattr(SQLiteResearchBackend, "search", erase)
            with pytest.raises(ValueError, match="stale negative trial"):
                await capture_native(memory, cohort, "case", query="dispatch", field="dock",
                                     training_revision=pin("approved"))
    asyncio.run(run())
