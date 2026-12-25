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


@pytest.mark.parametrize("value", ["龍" * 135, "a\tb", "⚡" * 36, 'quote"\\'])
def test_field_envelope_is_reversible(value):
    from json import loads
    from types import SimpleNamespace
    import zlib
    from experiments.public_longmemeval.v8_native_skill import _wire

    item = SimpleNamespace(id="source", text="unit = " + value)
    frame = _wire("catalog", "unit", [item], framed=True)
    assert len(frame) <= 256
    raw = frame if frame.startswith(b"[") else zlib.decompress(frame)
    assert loads(raw) == ["catalog", "unit", [["source", item.text]]]


def test_blind_followup_and_framing_ablation(tmp_path):
    from dataclasses import replace
    from experiments.public_longmemeval.v8_native_skill import FRAMED

    async def run():
        a = await trace(tmp_path, "bakery", "bread", "oven", "oven = Amber", train=True)
        b = await trace(tmp_path, "theater", "show", "seat", "seat = Gold", train=True)
        pins = frozenset((pin("bakery"), pin("theater")))
        skill = distill((a.trial, b.trial), target_tool=FRAMED, authorized=pins)
        rows = []
        opaque = "".join(pin(str(i)) for i in range(7))
        for task, query, field, value in (
            ("geology", "mineral", "strata", "sandstone limestone " * 13),
            ("warehouse", "supplies", "carton", "tray 40mm " * 25),
            ("garden", "orchard", "variety", "Honeycrisp"),
            ("lab", "analyzer", "analyzer", None),
            ("workshop", "bench", "bench", "Pine"),
            ("registry", "register", "badge", None),
            ("museum", "display", "artifact", opaque),
        ):
            scope = MemoryScope("sandbox", user_id=task, session_id="one")
            cohort = Cohort(task, task, FRAMED, datetime(2026, 2, 1, tzinfo=UTC))
            async with AgentMemory.local(tmp_path / (task + ".db"), scope=scope) as memory:
                await memory.remember(query + " briefing.")
                if value is not None:
                    await memory.remember(field + " = " + value.rstrip())
                kwargs = dict(case_id=task, query=query, field=field)
                arms = await replay_transfer(memory, cohort, skill=skill, authorized=pins,
                                             enabled_sha256=skill.fingerprint, **kwargs)
                arms["plain"] = await capture_native(
                    memory, replace(cohort, tool_version=CONTRACT), **kwargs,
                )
                assert all(t.trial is None for t in arms.values())
                assert all(t.peak_bytes <= 256 for k, t in arms.items() if k != "legacy")
                rows.append(arms)
        for name in ("legacy", "plain", "automatic", "candidate"):
            runs = [r[name] for r in rows]
            print(name, [r.recovered for r in runs], sum(r.searches for r in runs),
                  sum(r.calls for r in runs), sum(r.wire_bytes for r in runs),
                  max(r.peak_bytes for r in runs))
        assert [r["plain"].recovered for r in rows] == [False, False, True, False, True, False, False]
        expected = [True, True, True, False, True, False, False]
        for name in ("automatic", "candidate"):
            assert [r[name].recovered for r in rows] == expected
        assert rows[3]["candidate"].searches == 1 and rows[3]["automatic"].searches == 2
        assert rows[5]["candidate"].searches == 2  # no suppression by unseen answer
        assert rows[0]["plain"].truncated and not rows[0]["candidate"].truncated
        assert rows[-1]["legacy"].recovered and not rows[-1]["candidate"].recovered
        assert sum(r["candidate"].searches for r in rows) == 12
        assert sum(r["automatic"].searches for r in rows) == 13
    asyncio.run(run())


def test_truncated_field_refuses_training_and_long_field_regression(tmp_path):
    from dataclasses import replace
    from experiments.public_longmemeval.v8_native_skill import FRAMED

    async def run():
        scope = MemoryScope("sandbox", user_id="factory", session_id="one")
        cohort = Cohort("factory", "factory", CONTRACT, datetime(2026, 2, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / "factory.db", scope=scope) as memory:
            await memory.remember("Inventory briefing.")
            await memory.remember("serial = " + "x" * 220)
            await memory.remember("strata = " + ("sandstone limestone " * 13).rstrip())
            kwargs = dict(case_id="factory", query="inventory", field="serial")
            old = await capture_native(memory, cohort, **kwargs)
            new = await capture_native(memory, replace(cohort, tool_version=FRAMED), **kwargs)
            assert not old.recovered and new.recovered and new.peak_bytes <= 256
            with pytest.raises(ValueError, match="partial field"):
                await capture_native(memory, cohort, "clip", query="inventory", field="strata",
                                     training_revision=pin("factory"))
    asyncio.run(run())


def test_segment_integrity_and_budget():
    from experiments.public_longmemeval.v8_native_skill import _receive, _segments

    for length in (256, 257, 476):
        wire = b"[" + b"a" * (length - 1)
        pieces = _segments(wire)
        assert _receive(pieces, 512) == wire
        with pytest.raises(ValueError):
            _receive(pieces, sum(map(len, pieces)) - 1)
    first, second = pieces
    for damaged in ((first,), (second,), (second, first), (first, second, second),
                    (first, second[:-1]), (first, second[:-1] + b"b"), _segments(b"b" * 477)):
        with pytest.raises(ValueError):
            _receive(damaged, 512)


def test_segmented_field_ablation(tmp_path):
    from dataclasses import replace
    from experiments.public_longmemeval.v8_native_skill import FRAMED, SEGMENTED

    async def run():
        a = await trace(tmp_path, "bank", "deposit", "branch", "branch = Amber", train=True)
        b = await trace(tmp_path, "venue", "ticket", "balcony", "balcony = Blue", train=True)
        pins = frozenset((pin("bank"), pin("venue")))
        skill = distill((a.trial, b.trial), target_tool=SEGMENTED, authorized=pins)
        rows = []
        opaque = "".join(pin(str(i)) for i in range(7))
        for task, query, field, value in (
            ("museum", "display", "artifact", opaque),
            ("factory", "process", "recipe", "".join(pin("new" + str(i)) for i in range(6))),
            ("market", "product", "vendor", "Green"),
            ("survey", "station", "station", None),
            ("service", "vehicle", "vin", None),
            ("customs", "cargo", "manifest", opaque + "".join(pin("extra" + str(i)) for i in range(7))),
        ):
            scope = MemoryScope("sandbox", user_id=task, session_id="one")
            cohort = Cohort(task, task, SEGMENTED, datetime(2026, 3, 1, tzinfo=UTC))
            async with AgentMemory.local(tmp_path / (task + ".db"), scope=scope) as memory:
                await memory.remember(query + " briefing.")
                if value:
                    await memory.remember(field + " = " + value)
                kwargs = dict(case_id=task, query=query, field=field)
                arms = await replay_transfer(memory, cohort, skill=skill, authorized=pins,
                                             enabled_sha256=skill.fingerprint, **kwargs)
                arms["framed"] = await capture_native(
                    memory, replace(cohort, tool_version=FRAMED), one_shot=query == field, **kwargs,
                )
                for name, arm in arms.items():
                    if name != "legacy":
                        assert arm.peak_bytes <= 256 and arm.wire_bytes <= 512
                        assert arm.trial is None
                rows.append(arms)
        for name in ("framed", "automatic", "dedup", "candidate"):
            runs = [r[name] for r in rows]
            print(name, [r.recovered for r in runs], sum(r.searches for r in runs),
                  sum(r.calls for r in runs), sum(r.wire_bytes for r in runs),
                  max(r.peak_bytes for r in runs), sum(r.segments for r in runs),
                  max(r.wire_bytes for r in runs))
        assert [r["framed"].recovered for r in rows] == [False, False, True, False, False, False]
        assert [r["candidate"].recovered for r in rows] == [True, True, True, False, False, False]
        assert all(r["candidate"] == r["dedup"] for r in rows)
        assert all(r["candidate"].segments == 3 for r in rows[:2])
        assert all(r["candidate"].peak_bytes == 256 for r in rows[:2])
        assert sum(r["candidate"].searches for r in rows) == 11
        assert sum(r["candidate"].segments for r in rows) == 13
        assert sum(r["framed"].segments for r in rows) == 11
        assert rows[3]["candidate"].searches == 1 and rows[3]["automatic"].searches == 2
        assert sum(r["candidate"].wire_bytes for r in rows) > sum(r["framed"].wire_bytes for r in rows)
    asyncio.run(run())


def test_segment_missing_after_pack_cannot_be_learned(tmp_path, monkeypatch):
    from experiments.public_longmemeval import v8_native_skill as module

    receive = module._receive
    sizes = []

    def lose_last(parts, remaining):
        sizes.append(len(parts))
        return receive(parts[:1], remaining)

    monkeypatch.setattr(module, "_receive", lose_last)

    async def run():
        scope = MemoryScope("sandbox", user_id="vault", session_id="one")
        cohort = Cohort("vault", "vault", module.SEGMENTED, datetime(2026, 3, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / "vault.db", scope=scope) as memory:
            await memory.remember("Locker briefing.")
            await memory.remember("inventory = " + "".join(pin("id" + str(i)) for i in range(6)))
            with pytest.raises(ValueError, match="incomplete native trace"):
                await capture_native(memory, cohort, "vault", query="locker", field="inventory",
                                     training_revision=pin("vault"))
            assert sizes == [1, 2]
    asyncio.run(run())


def test_learned_field_route_vs_both_fixed_routes_and_drift(tmp_path):
    """Controlled transfer. Two equivalent field names, no duplicate searches."""
    from experiments.public_longmemeval.v8_native_skill import SEGMENTED, replay_alias_routes

    async def run():
        trials = []
        for family, field, alias, stored, action in (
            ("rail", "identifier", "code", "code", True),
            ("parking", "identifier", "code", "code", False),
            ("hotel", "identifier", "code", "code", True),
            ("bicycle", "identifier", "code", "code", False),
            ("station", "location", "site", "location", True),
            ("library", "location", "site", "location", False),
            ("museum", "location", "site", "location", True),
            ("cinema", "location", "site", "location", False),
        ):
            scope = MemoryScope("fixture", user_id=family, session_id="one")
            cohort = Cohort(family, family, NATIVE, datetime(2026, 1, 1, tzinfo=UTC))
            async with AgentMemory.local(tmp_path / (family + ".db"), scope=scope) as m:
                await m.remember(family + " briefing.")
                await m.remember(stored + " = Example")
                trace = await capture_native(m, cohort, family, query=family, field=field,
                                             alias=alias, prefer_alias=action, training_revision=pin(family))
                assert trace.trial.succeeded == ((alias if action else field) == stored)
                trials.append(trace.trial)
        pins = frozenset(t.revision_sha256 for t in trials)
        skill = distill(tuple(trials), target_tool=SEGMENTED, authorized=pins)
        results, costs = [], []
        # Include schema drift in both directions, and a genuinely missing key.
        for family, field, alias, stored in (
            ("parcel", "identifier", "code", "code"),
            ("flight", "identifier", "code", "code"),
            ("concert", "location", "site", "location"),
            ("clinic", "location", "site", "location"),
            ("migration", "identifier", "code", "identifier"),
            ("relocation", "location", "site", "site"),
            ("absent", "location", "site", None),
        ):
            scope = MemoryScope("fixture", user_id=family, session_id="one")
            cohort = Cohort(family, family, SEGMENTED, datetime(2026, 3, 1, tzinfo=UTC))
            async with AgentMemory.local(tmp_path / (family + ".db"), scope=scope) as m:
                await m.remember(family + " briefing.")
                if stored:
                    await m.remember(stored + " = Emerald")
                opts = dict(query=family, field=field, alias=alias, skill=skill,
                            enabled_sha256=skill.fingerprint)
                arms = await replay_alias_routes(m, cohort, family, authorized=pins, include_joint=True, **opts)
                assert all(t.searches == 2 and t.wire_bytes <= 512 and t.peak_bytes <= 256 for t in arms)
                results.append(tuple(int(t.recovered) for t in arms))
                costs.append([(t.searches, t.calls, t.wire_bytes) for t in arms])
                if family == "parcel":
                    revoked = await replay_alias_routes(m, cohort, family,
                                                        authorized=pins - {pin("rail")}, **opts)
                    assert revoked[2] == revoked[0]
                    strong = await replay_alias_routes(m, cohort, family, authorized=pins,
                                                       include_joint=True, strong_fallback=True, **opts)
                    assert strong[2] == strong[3]
                    revoked_strong = await replay_alias_routes(
                        m, cohort, family, authorized=pins - {pin("rail")},
                        include_joint=True, strong_fallback=True, **opts,
                    )
                    assert revoked_strong[2] == revoked_strong[3]
                    assert revoked_strong[2].recovered and not revoked_strong[0].recovered
                    with pytest.raises(ValueError, match="native to segmented"):
                        await replay_alias_routes(m, cohort, family, authorized=pins,
                                                  strong_fallback=True, **opts)
        scope = MemoryScope("fixture", user_id="delivery", session_id="one")
        cohort = Cohort("delivery", "delivery", SEGMENTED, datetime(2026, 3, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / "delivery.db", scope=scope) as m:
            await m.remember("code = Emerald")
            args = dict(query="code number", field="identifier", alias="code", skill=skill,
                        include_joint=True, strong_fallback=True, verify_full_scope=True)
            for enabled, revisions in ((skill.fingerprint, pins), (None, pins),
                                       (skill.fingerprint, pins - {pin("rail")})):
                shadow = []
                arms = await replay_alias_routes(
                    m, cohort, "delivery", enabled_sha256=enabled, authorized=revisions,
                    shadow_actions=shadow, **args,
                )
                # A unique already-visible value has no learned route proposal.
                assert shadow == [None] and arms[2] == arms[3]
                assert arms[2].recovered and arms[2].searches == 1 and arms[2].scope_checks == 2
        # Fresh users/families: both approved route preferences must retain
        # counterevidence, not only the no-rule or revoked branches.
        for family, field, alias, expected_action in (
            ("conflict-alias", "identifier", "code", "alias"),
            ("conflict-canonical", "location", "site", "canonical"),
        ):
            scope = MemoryScope("fixture", user_id=family, session_id="one")
            cohort = Cohort(family, family, SEGMENTED, datetime(2026, 3, 1, tzinfo=UTC))
            async with AgentMemory.local(tmp_path / (family + ".db"), scope=scope) as m:
                await m.remember("Dispatch briefing.")
                await m.remember(field + " = Amber")
                await m.remember(alias + " = Green")
                opts = dict(query="dispatch", field=field, alias=alias, skill=skill,
                            enabled_sha256=skill.fingerprint, include_joint=True,
                            strong_fallback=True)
                shadow = []
                arms = await replay_alias_routes(m, cohort, family, authorized=pins,
                                                 shadow_actions=shadow, **opts)
                assert shadow == [expected_action]
                assert skill.propose(arms[0].observation, enabled_sha256=skill.fingerprint,
                                     authorized=pins) == expected_action
                assert arms[2] == arms[3] and not arms[2].recovered
                assert all(x.trial is None and x.searches == 2
                           and x.wire_bytes <= 512 and x.peak_bytes <= 256 for x in arms)
                revoked = await replay_alias_routes(m, cohort, family,
                                                    authorized=pins - {pin("rail")},
                                                    shadow_actions=shadow, **opts)
                assert shadow == [expected_action, None]
                assert revoked[2] == revoked[3] and not revoked[2].recovered
                print("conflict", expected_action, [x.recovered for x in arms])
        print("canonical, alias, learned, joint", results)
        print("searches/calls/bytes", [tuple(map(sum, zip(*arm))) for arm in zip(*costs)])
        assert [x[:3] for x in results] == [(0, 1, 1)]*2 + [(1, 0, 1)]*2 + [(1, 0, 0), (0, 1, 0), (0, 0, 0)]
        assert [x[-1] for x in results] == [1, 1, 1, 1, 1, 1, 0]
    asyncio.run(run())


def test_joint_conflict(tmp_path):
    from experiments.public_longmemeval.v8_native_skill import SEGMENTED

    async def run():
        for case, a, b in (("clash", "Amber", "Green"), ("same", "Amber", "Amber"),
                           ("early", "Dispatch", "Red")):
            scope = MemoryScope("fixture", user_id=case, session_id="one")
            cohort = Cohort(case, case, SEGMENTED, datetime(2026, 3, 1, tzinfo=UTC))
            async with AgentMemory.local(tmp_path / (case + ".db"), scope=scope) as m:
                await m.remember("Dispatch briefing.")
                await m.remember("identifier = " + a)
                await m.remember("code = " + b)
                options = dict(query="dispatch", field="identifier", alias="code", joint_lookup=True)
                trace = await capture_native(m, cohort, case, **options)
                if case == "early":
                    prior = await capture_native(m, cohort, case, **{**options, "joint_lookup": False})
                    assert prior.recovered and prior.searches == 1
                assert trace.recovered == (a == b)
                assert trace.searches == 2 and trace.peak_bytes <= 256 and trace.wire_bytes <= 512
                with pytest.raises(ValueError, match="evaluation only"):
                    await capture_native(m, cohort, case, training_revision=pin(case), **options)
                with pytest.raises(ValueError, match="evaluation only"):
                    await capture_native(m, cohort, case, prefer_alias=True, **options)
                with pytest.raises(ValueError, match="evaluation only"):
                    await capture_native(m, cohort, case, query="dispatch", field="identifier",
                                         joint_lookup=True)
    asyncio.run(run())


def test_field_state_version_and_partial_prefix_fallback():
    from experiments.public_longmemeval.v8_native_skill import _field_context
    from agent_memory.evaluation.evidence import _digest

    scope = MemoryScope("sandbox", user_id="one", session_id="one")

    def context(values, alias=None, *, truncated=False, incomplete=False):
        return _field_context(scope, "dock", alias, values, truncated=truncated, incomplete=incomplete)

    empty = context({})
    assert empty[0] is not None and empty[1:] == (("stop", "followup"), "stop")
    assert empty[0] != _digest(("field-gap/1", scope.tenant_id, scope.namespace,
                                scope.workspace_id, scope.agent_id, 0))
    assert len({context(v)[0] for v in ({}, {"a": []}, {"a": [], "b": []})}) == 3
    assert context({}, truncated=True) == (None, ("stop", "followup"), "followup")
    assert context({"a": []}, incomplete=True) == (None, ("stop", "followup"), "followup")
    assert context({}, "pier", truncated=True) == (None, ("canonical", "alias"), "canonical")
    assert context({}, "pier")[0] != context({}, "wharf")[0]
    assert context({"a": []})[1:] == (("stop",), "stop")


def test_initial_partial_native_prefix_has_no_transfer_state(tmp_path, monkeypatch):
    # Exercise the actual native reader path and inject an observed partial
    # source at its integrity boundary; this is not a real clipping benchmark.
    from experiments.public_longmemeval import v8_native_skill

    async def run():
        scope = MemoryScope("sandbox", user_id="partial", session_id="one")
        cohort = Cohort("partial", "partial", CONTRACT, datetime(2026, 2, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / "partial.db", scope=scope) as memory:
            await memory.remember("Dispatch briefing.")
            args = dict(case_id="partial", query="dispatch", field="dock", one_shot=True)
            normal = await capture_native(memory, cohort, **args)
            assert normal.observation.memory_sha256 is not None
            monkeypatch.setattr(v8_native_skill, "complete_source_metadata_matches", lambda _: False)
            partial = await capture_native(memory, cohort, **args)
            assert partial.truncated and partial.trial is None
            assert partial.observation.memory_sha256 is None
            assert partial.observation.prefix_sha256 != normal.observation.prefix_sha256
            assert partial.observation.baseline == "followup"
    asyncio.run(run())

@pytest.mark.parametrize("training", [False, True])
@pytest.mark.parametrize("partial_wave", [1, 2])
def test_native_batch_partial_reason_never_becomes_a_learning_trial(
    tmp_path, monkeypatch, training, partial_wave
):
    """Inject a transport partial flag after a real SQLite search, not a fake trace."""
    from dataclasses import replace
    from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend

    async def run():
        scope = MemoryScope("sandbox", user_id="partial-batch", session_id="one")
        cohort = Cohort("partial-batch", "partial-batch", NATIVE if training else CONTRACT,
                        datetime(2026, 2, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / "partial-batch.db", scope=scope) as memory:
            await memory.remember("Dispatch briefing.")
            await memory.remember("dock = East")
            args = dict(case_id="partial-batch", query="dispatch", field="dock",
                        training_revision=pin("partial-batch") if training else None)
            control = await capture_native(memory, cohort, **args)
            assert control.searches == 2 and control.recovered
            assert (control.trial is not None) == training
            search = SQLiteResearchBackend.search
            calls = []

            async def observed(self, contract, requirement, route, allowance):
                result = await search(self, contract, requirement, route, allowance)
                calls.append(route)
                if len(calls) == partial_wave:
                    return replace(result, partial_reason="injected_transport_partial")
                return result

            monkeypatch.setattr(SQLiteResearchBackend, "search", observed)
            with pytest.raises(ValueError, match="incomplete native trace"):
                await capture_native(memory, cohort, **args)
            assert len(calls) == 2
    asyncio.run(run())


def test_frozen_alias_route_misses_shift_and_accepts_conflict(tmp_path, monkeypatch):
    """Four synthetic families with paired variants, not independent QA trials."""
    from dataclasses import replace
    from experiments.public_longmemeval import v8_native_skill as native

    # A False recovery flag alone cannot distinguish a conflict from no evidence.
    # Observe the actual parsed values separately for each arm, outside the skill.
    observed = {}

    async def observe(*args, **kwargs):
        values = set()
        parse = native._field_values

        def inspect(records, field):
            found = parse(records, field)
            values.update(found)
            return found

        with monkeypatch.context() as patch:
            patch.setattr(native, "_field_values", inspect)
            result = await capture_native(*args, **kwargs)
        assert not result.truncated and result.recovered == (len(values) == 1)
        observed[id(result)] = values
        return result

    async def run():
        trials = []
        for family in ("loans", "canals", "theatres", "taxes"):
            scope = MemoryScope("fixture", user_id=family, session_id="one")
            cohort = Cohort(family, family, NATIVE, datetime(2026, 1, 1, tzinfo=UTC))
            async with AgentMemory.local(tmp_path / (family + ".db"), scope=scope) as memory:
                await memory.remember(family + " briefing.")
                await memory.remember("code = Example")
                trial = await capture_native(
                    memory, cohort, family, query=family, field="identifier", alias="code",
                    prefer_alias=family in ("loans", "canals"), training_revision=pin(family),
                )
                trials.append(trial.trial)
        pins = frozenset(t.revision_sha256 for t in trials)
        skill = distill(tuple(trials), target_tool=native.SEGMENTED, authorized=pins)
        monkeypatch.setattr(native, "capture_native", observe)
        from agent_memory.sqlite import SQLiteMemoryRepository

        search = SQLiteMemoryRepository.search
        requests = []

        async def record(self, query, limit):
            hits = await search(self, query, limit)
            requests.append((query.text, query.token_budget, limit,
                             tuple((item.id, item.score) for item in hits)))
            return hits

        monkeypatch.setattr(SQLiteMemoryRepository, "search", record)
        for family in ("luggage", "aquarium", "greenhouse", "exhibition"):
            scope = MemoryScope("fixture", user_id=family, session_id="one")
            cohort = Cohort(family, family, native.SEGMENTED, datetime(2026, 3, 1, tzinfo=UTC))
            for variant in ("base", "nuisance", "shift", "clash"):
                case = family + variant
                async with AgentMemory.local(tmp_path / (case + ".db"), scope=scope) as memory:
                    notice = "delayed" if variant == "nuisance" else "standard"
                    await memory.remember(f"{family} briefing {notice}.")
                    key = "identifier" if variant == "shift" else "code"
                    await memory.remember(key + " = Emerald")
                    if variant == "clash":
                        await memory.remember("identifier = Amber")
                    arms = await native.replay_alias_routes(
                        memory, cohort, case, query=family, field="identifier", alias="code",
                        skill=skill, enabled_sha256=skill.fingerprint, authorized=pins,
                        include_joint=True,
                    )
                    _, alias, learned, joint = arms
                    assert all(t.trial is None and t.searches == 2 and t.wire_bytes <= 512
                               and t.peak_bytes <= 256 for t in arms)
                    assert learned == alias
                    assert observed[id(learned)] == (set() if variant == "shift" else {"Emerald"})
                    expected = {"Emerald", "Amber"} if variant == "clash" else {"Emerald"}
                    assert observed[id(joint)] == expected
                    for mode, enabled, revisions in (
                        ("enabled", skill.fingerprint, pins), ("disabled", None, pins),
                        ("withdrawn", skill.fingerprint, pins - {pin("loans")}),
                    ):
                        requests.clear()
                        proposals = []
                        # Learning and withdrawal must guard both arms even
                        # when the optional fixed-order switch is omitted.
                        ordered = await native.replay_alias_routes(
                            memory, cohort, case, query=family, field="identifier", alias="code",
                            skill=skill, enabled_sha256=enabled, authorized=revisions,
                            include_joint=True, strong_fallback=True,
                            learn_joint_order=True, shadow_actions=proposals,
                        )
                        candidate, checked = ordered[2:]
                        assert proposals == (["alias"] if mode == "enabled" else [None])
                        order = "code identifier" if mode == "enabled" else "identifier code"
                        assert [r[0] for r in requests] == [
                            family, "identifier", family, order,
                            family, "code", family, "identifier code",
                        ]
                        # Check the actual SQLite hits and budget, not only text.
                        assert requests[3][1:] == requests[7][1:]
                        assert candidate == checked
                        assert candidate.scope_checks == (0 if variant == "clash" else 2)
                        assert candidate == replace(joint, scope_checks=candidate.scope_checks)
                        assert observed[id(candidate)] == observed[id(checked)] == expected
                        print("JOINT_ORDER", case, mode, requests[3][0], candidate.recovered,
                              candidate.searches, candidate.calls, candidate.wire_bytes)

    asyncio.run(run())


def test_complete_prefix_avoids_repeat_but_incomplete_scope_still_checks_both(tmp_path):
    """No single-key hit or empty follow-up can certify field completeness."""
    from experiments.public_longmemeval.v8_native_skill import SEGMENTED

    async def run():
        for family, field, alias, query, rows, complete, recovered in (
            ("shipping", "dock", "gate", "gate number", ("gate = East",), True, True),
            ("booking", "hotel", "property", "hotel name", ("hotel = June",), True, True),
            ("duplicate", "dock", "gate", "gate dock", ("gate = East", "dock = East"), True, True),
            ("shift", "dock", "gate", "dispatch", ("dock = Emerald",), False, True),
            ("conflict", "dock", "gate", "gate number",
             ("gate = East", "dock = Red"), False, False),
            ("malformed", "dock", "gate", "gate dock",
             ("gate = East", "dock = Red\nAdditional details"), False, False),
            ("visible", "dock", "gate", "gate dock", ("gate = East", "dock = Red"), False, False),
            ("unknown", "dock", "gate", "gate number", ("gate = East", "Notice"), False, False),
        ):
            scope = MemoryScope("fixture", user_id=family, session_id="one")
            cohort = Cohort(family, family, SEGMENTED, datetime(2026, 3, 1, tzinfo=UTC))
            async with AgentMemory.local(tmp_path / (family + ".db"), scope=scope) as memory:
                for row in rows:
                    await memory.remember(row)
                args = dict(query=query, field=field, alias=alias, joint_lookup=True)
                control = await capture_native(memory, cohort, family, **args)
                trial = await capture_native(memory, cohort, family, verify_full_scope=True, **args)
                assert trial.observation == control.observation and trial.trial is None
                assert trial.recovered is recovered and trial.peak_bytes <= 256
                assert trial.wire_bytes <= 512 and control.scope_checks == 0
                if complete:
                    assert (control.searches, trial.searches, trial.scope_checks) == (2, 1, 2)
                    assert not control.recovered and trial.wire_bytes < control.wire_bytes
                else:
                    assert trial.searches == control.searches == 2
                    assert trial.recovered == control.recovered
                    assert trial.calls == control.calls and trial.wire_bytes == control.wire_bytes
                print("SCOPE_ABLATION", family, (control.recovered, trial.recovered),
                      (control.searches, trial.searches), (control.calls, trial.calls),
                      (control.wire_bytes, trial.wire_bytes), trial.scope_checks)
    asyncio.run(run())


def test_complete_prefix_rechecked_at_delivery_and_opt_out(tmp_path, monkeypatch):
    from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
    from experiments.public_longmemeval.v8_native_skill import SEGMENTED

    async def run():
        scope = MemoryScope("fixture", user_id="late", session_id="one")
        cohort = Cohort("late", "late", SEGMENTED, datetime(2026, 3, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / "late.db", scope=scope) as memory:
            await memory.remember("gate = East")
            args = dict(query="gate number", field="dock", alias="gate", joint_lookup=True)
            with pytest.raises(ValueError, match="joint"):
                await capture_native(memory, cohort, "late", query="dispatch", field="dock",
                                     verify_full_scope=True)
            guards = []
            finalize = SQLiteResearchBackend.finalize

            async def insert(self, contract, bundles, receipts, allowance):
                guards.append(len(bundles))
                if len(guards) == 2:
                    await memory.remember("dock = Red")
                return await finalize(self, contract, bundles, receipts, allowance)

            monkeypatch.setattr(SQLiteResearchBackend, "finalize", insert)
            with pytest.raises(ValueError, match="evidence_changed_before_delivery"):
                await capture_native(memory, cohort, "late", verify_full_scope=True, **args)
            assert guards == [1, 1]
            fallback = await capture_native(memory, cohort, "late", verify_full_scope=False, **args)
            assert not fallback.recovered and fallback.searches == 2 and fallback.scope_checks == 0
    asyncio.run(run())


def test_scope_check_includes_inherited_rows_and_refuses_other_source_kinds(tmp_path):
    from experiments.public_longmemeval.v8_native_skill import SEGMENTED

    async def run():
        path = tmp_path / "scope-inventory.db"
        scope = MemoryScope("fixture", user_id="buyer", session_id="one")
        cohort = Cohort("buyer", "order", SEGMENTED, datetime(2026, 3, 1, tzinfo=UTC))
        args = dict(query="gate number", field="dock", alias="gate", joint_lookup=True)
        async with AgentMemory.local(path, scope=MemoryScope("fixture", user_id="other")) as other:
            await other.remember("dock = Foreign")
        async with AgentMemory.local(path, scope=scope) as memory:
            await memory.remember("gate = East")
            initial = await capture_native(memory, cohort, "order", verify_full_scope=True, **args)
            assert initial.recovered and initial.searches == 1
            disabled = await capture_native(memory, cohort, "order", **args)
            assert not disabled.recovered and disabled.searches == 2 and disabled.scope_checks == 0
            async with AgentMemory.local(path, scope=MemoryScope("fixture")) as parent:
                await parent.remember("dock = West")
            current = await capture_native(memory, cohort, "order", verify_full_scope=True, **args)
            assert not current.recovered and current.searches == 2 and current.scope_checks == 1

        async with AgentMemory.local(tmp_path / "claim.db", scope=scope) as memory:
            await memory.remember("gate = East", claims=(
                {"key": "owner", "value": "Alice", "text": "Alice"},
            ))
            current = await capture_native(memory, cohort, "order", verify_full_scope=True, **args)
            assert not current.recovered and current.searches == 2 and current.scope_checks == 1
    asyncio.run(run())


def test_ordered_joint_cannot_repeat_the_initial_query(tmp_path, monkeypatch):
    from agent_memory.sqlite import SQLiteMemoryRepository
    from experiments.public_longmemeval.v8_native_skill import SEGMENTED

    async def run():
        scope = MemoryScope("fixture", user_id="name", session_id="one")
        cohort = Cohort("name", "name", SEGMENTED, datetime(2026, 3, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / "order.db", scope=scope) as memory:
            await memory.remember("code = East")
            requests = []
            search = SQLiteMemoryRepository.search

            async def record(self, query, limit):
                requests.append(query.text)
                return await search(self, query, limit)

            monkeypatch.setattr(SQLiteMemoryRepository, "search", record)
            args = dict(field="identifier", alias="code", joint_lookup=True, joint_alias_first=True)
            await capture_native(memory, cohort, "first", query="code identifier", **args)
            assert requests == ["code identifier", "identifier code"]
            with pytest.raises(ValueError, match="repeats"):
                await capture_native(memory, cohort, "invalid", query="identifier code", **args)
            assert len(requests) == 2
            with pytest.raises(ValueError, match="joint"):
                await capture_native(memory, cohort, "single", query="booking", field="identifier",
                                     alias="code", joint_alias_first=True)
    asyncio.run(run())


@pytest.mark.parametrize("alias_first", [False, True])
def test_joint_scope_rejects_conflict_below_top_k(tmp_path, alias_first):
    """Both orderings can miss the very same counterclaim at the search limit."""
    from experiments.public_longmemeval.v8_native_skill import SEGMENTED

    async def run():
        scope = MemoryScope("fixture", user_id="warehouse", session_id="one")
        cohort = Cohort("warehouse", "shipment", SEGMENTED, datetime(2026, 5, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / "crowded.db", scope=scope) as memory:
            await memory.remember("dispatch briefing.")
            await memory.remember("gate = Blue with older restriction and longer explanatory text")
            for i in range(6):
                await memory.remember("gate = Coral" + " " * i)
            args = dict(query="dispatch", field="dock", alias="gate", joint_lookup=True,
                        joint_alias_first=alias_first)
            control = await capture_native(memory, cohort, "crowded", **args)
            trial = await capture_native(memory, cohort, "crowded", verify_full_scope=True, **args)
            assert control.recovered and not trial.recovered
            assert trial.searches == control.searches == 2 and trial.scope_checks == 1
            assert trial.wire_bytes == control.wire_bytes and trial.trial is None

    asyncio.run(run())


def test_followup_scope_is_rechecked_before_delivery(tmp_path, monkeypatch):
    from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
    from experiments.public_longmemeval.v8_native_skill import SEGMENTED

    async def run():
        scope = MemoryScope("fixture", user_id="transfer", session_id="one")
        cohort = Cohort("transfer", "carriage", SEGMENTED, datetime(2026, 5, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / "changed.db", scope=scope) as memory:
            await memory.remember("dispatch briefing.")
            await memory.remember("gate = Coral")
            guards = []
            finalize = SQLiteResearchBackend.finalize

            async def insert(self, contract, bundles, receipts, allowance):
                guards.append(len(bundles))
                if guards == [1, 2, 2]:
                    await memory.remember("dock = Blue")
                return await finalize(self, contract, bundles, receipts, allowance)

            monkeypatch.setattr(SQLiteResearchBackend, "finalize", insert)
            with pytest.raises(ValueError, match="evidence_changed_before_delivery"):
                await capture_native(memory, cohort, "late", query="dispatch", field="dock",
                                     alias="gate", joint_lookup=True, verify_full_scope=True)
            assert guards == [1, 2, 2]

    asyncio.run(run())


def test_followup_duplicate_consensus_requires_same_origin_and_no_hidden_change(tmp_path):
    from experiments.public_longmemeval.v8_native_skill import SEGMENTED

    async def run():
        scope = MemoryScope("fixture", user_id="inventory", session_id="one")
        cohort = Cohort("inventory", "load", SEGMENTED, datetime(2026, 5, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / "repeats.db", scope=scope) as memory:
            await memory.remember("dispatch briefing.")
            for i in range(9):
                await memory.remember("gate = Coral" + " " * i)
            args = dict(query="dispatch", field="dock", alias="gate", joint_lookup=True,
                        verify_full_scope=True)
            first = await capture_native(memory, cohort, "repeats", **args)
            assert first.recovered and first.searches == 2 and first.scope_checks == 2
            # The same text in an inherited, unrepresented partition cannot
            # be certified as a local duplicate by a text comparison alone.
            async with AgentMemory.local(tmp_path / "repeats.db", scope=MemoryScope("fixture")) as parent:
                for i in range(5):
                    await parent.remember("gate = Coral", metadata={"review": str(i)})
            changed = await capture_native(memory, cohort, "repeats", **args)
            assert not changed.recovered

    asyncio.run(run())


def test_followup_consensus_inventory_is_bounded(tmp_path):
    from experiments.public_longmemeval.v8_native_skill import SEGMENTED

    async def run():
        scope = MemoryScope("fixture", user_id="inventory", session_id="one")
        cohort = Cohort("inventory", "load", SEGMENTED, datetime(2026, 5, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / "bounded.db", scope=scope) as memory:
            await memory.remember("dispatch briefing.")
            for i in range(31):
                await memory.remember("gate = Coral" + " " * i)
            args = dict(query="dispatch", field="dock", alias="gate", joint_lookup=True,
                        verify_full_scope=True)
            at_limit = await capture_native(memory, cohort, "full", **args)
            assert at_limit.recovered
            await memory.remember("gate = Coral")
            over_limit = await capture_native(memory, cohort, "over", **args)
            assert not over_limit.recovered and over_limit.scope_checks == 1

    asyncio.run(run())
