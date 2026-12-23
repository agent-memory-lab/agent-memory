"""Controlled task families over live SQLite. No public benchmark labels."""
import asyncio
from datetime import UTC, datetime
from hashlib import sha256

import pytest

from agent_memory import AgentMemory, MemoryScope
from experiments.public_longmemeval.v8_native_skill import CONTRACT, NATIVE, capture_native, replay_transfer
from experiments.public_longmemeval.v8_policy_replay import Cohort
from experiments.public_longmemeval.v8_skill_replay import distill


def pin(key):
    return sha256(key.encode()).hexdigest()


async def trace(root, family, query, field, row, *, train=False, tenant="sandbox"):
    scope = MemoryScope(tenant, user_id=family, session_id="one")
    cohort = Cohort(family, family, NATIVE if train else CONTRACT,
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
        skill = distill((a.trial, b.trial), target_tool=CONTRACT, authorized=pins)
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
        assert not distill((a.trial, b.trial, bad.trial), target_tool=CONTRACT,
                           authorized=pins | {pin("unknown")}).rules
    asyncio.run(run())


def test_native_trace_rejects_foreign_cohort(tmp_path):
    async def run():
        scope = MemoryScope("sandbox", user_id="one", session_id="one")
        async with AgentMemory.local(tmp_path / "scope.db", scope=scope) as memory:
            other = Cohort("two", "transfer", CONTRACT, datetime(2026, 2, 1, tzinfo=UTC))
            with pytest.raises(ValueError, match="cohort"):
                await capture_native(memory, other, "test", query="dispatch", field="dock")
    asyncio.run(run())


def test_later_hits_never_change_the_decision_prefix(tmp_path):
    async def run():
        scope = MemoryScope("sandbox", user_id="one", session_id="one")
        cohort = Cohort("one", "transfer", CONTRACT, datetime(2026, 2, 1, tzinfo=UTC))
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
        cohort = Cohort("one", "transfer", CONTRACT, datetime(2026, 2, 1, tzinfo=UTC))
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
        cohort = Cohort("one", "transfer", CONTRACT, datetime(2026, 2, 1, tzinfo=UTC))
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


def test_cross_implementation_replay(tmp_path):
    """Same SQLite snapshots, paired old/new searches, then held-out policy replay."""
    async def run():
        a = await trace(tmp_path, "booking", "itinerary", "platform", "platform = Alpha", train=True)
        b = await trace(tmp_path, "archive", "checkout", "shelf", "shelf = North", train=True)
        pins = frozenset((pin("booking"), pin("archive")))
        skill = distill((a.trial, b.trial), target_tool=CONTRACT, authorized=pins)
        await verify_transfer(tmp_path, skill, pins)
    asyncio.run(run())


async def verify_transfer(tmp_path, skill, pins):
    rows = []
    for family, query, field, row in (
        ("shipping", "dispatch", "dock", "dock = East"),
        ("events", "conference", "room", "room = Blue"),
        ("empty", "invoice", "currency", None),
        ("direct", "aisle", "aisle", "aisle = Red"),
        ("large", "inventory", "serial", "serial = " + "x" * 220),
    ):
        scope = MemoryScope("sandbox", user_id=family, session_id="one")
        cohort = Cohort(family, family, CONTRACT, datetime(2026, 2, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / (family + ".db"), scope=scope) as memory:
            await memory.remember(query + " briefing.")
            if row:
                await memory.remember(row)
            kwargs = dict(case_id=family, query=query, field=field, skill=skill,
                          enabled_sha256=skill.fingerprint)
            arms = await replay_transfer(memory, cohort, authorized=pins, **kwargs)
            assert not any(t.trial for t in arms.values())
            rows.append(arms)
            if family == "shipping":
                revoked = await replay_transfer(memory, cohort, authorized=pins - {pin("archive")},
                                                **kwargs)
                assert revoked["candidate"] == revoked["single"]
                assert revoked["automatic"].recovered and not revoked["candidate"].recovered
    for arm, expected in (
        ("legacy", ([True, True, False, True, True], 9, 29)),
        ("single", ([False, False, False, True, False], 5, 16)),
        ("automatic", ([True, True, False, True, False], 9, 26)),
        ("candidate", ([True, True, False, True, False], 9, 26)),
    ):
        runs = [row[arm] for row in rows]
        actual = ([t.recovered for t in runs], sum(t.searches for t in runs),
                  sum(t.calls for t in runs))
        print(arm, actual, "field JSON bytes", sum(t.wire_bytes for t in runs))
        assert actual == expected
    assert all(r["automatic"] == r["candidate"] for r in rows)
    assert rows[-1]["legacy"].wire_bytes > 256 and rows[-1]["candidate"].wire_bytes < 256



def test_free_form_versions_cannot_fake_tool_transfer(tmp_path):
    async def run():
        scope = MemoryScope("sandbox", user_id="one", session_id="one")
        async with AgentMemory.local(tmp_path / "tool.db", scope=scope) as memory:
            made_up = Cohort("one", "transfer", "new", datetime(2026, 2, 1, tzinfo=UTC))
            with pytest.raises(ValueError, match="implementation"):
                await capture_native(memory, made_up, "test", query="dispatch", field="dock")
    asyncio.run(run())


def test_version_dispatch_uses_distinct_live_kernel_methods(tmp_path, monkeypatch):
    from agent_memory.kernel import MemoryKernel

    calls = []
    native, contracted = MemoryKernel.retrieve, MemoryKernel.retrieve_for_contract

    async def plain(self, query):
        calls.append(("plain", query.text))
        return await native(self, query)

    async def bound(self, contract, *, reader_budget):
        calls.append((reader_budget.tokenizer, contract.query.text))
        return await contracted(self, contract, reader_budget=reader_budget)

    monkeypatch.setattr(MemoryKernel, "retrieve", plain)
    monkeypatch.setattr(MemoryKernel, "retrieve_for_contract", bound)

    async def run():
        old = await trace(tmp_path, "a", "shipping", "dock", "dock = East", train=True)
        new = await trace(tmp_path, "b", "shipping", "dock", "dock = East")
        assert old.recovered and new.recovered
        assert calls == [("plain", "shipping"), ("plain", "dock"),
                         ("field-json-utf8/1", "shipping"), ("field-json-utf8/1", "dock")]
    asyncio.run(run())
