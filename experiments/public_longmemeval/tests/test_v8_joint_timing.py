"""Synthetic closed fields. Freeze before seeing any transfer observations."""

import asyncio
from datetime import UTC, datetime
from hashlib import sha256

import pytest

from agent_memory import AgentMemory, MemoryScope
from experiments.public_longmemeval import v8_native_skill as native
from experiments.public_longmemeval.v8_policy_replay import Cohort
from experiments.public_longmemeval.v8_skill_replay import distill


def fixture(family, field, alias, variant):
    options = dict(query=family, field=field, alias=alias)
    lines = [family + " briefing", alias + " = Coral"]
    if variant == "rename":
        lines[-1] = field + " = Coral"
    if variant == "conflict":
        lines.append(field + " = Blue")
    if variant == "noise":
        lines.append(family + " delayed")
    if variant == "dense":
        lines = [family + " briefing " + str(i) for i in range(4)]
        lines.extend([alias + " = Coral", field + " = Coral"])
    return options, lines


def trial_family(family, *, train=False):
    tool = native.FRAMED if train else native.SEGMENTED
    return (
        MemoryScope("fixture", user_id=family, session_id="one"),
        Cohort(family, family, tool, datetime(2026, 1 if train else 2, 1, tzinfo=UTC)),
    )


def test_early_joint_requires_guard_and_counts_real_queries(tmp_path, monkeypatch):
    from agent_memory.sqlite import SQLiteMemoryRepository

    async def run():
        scope, cohort = trial_family("garden")
        options, lines = fixture("garden", "identifier", "code", "base")
        async with AgentMemory.local(tmp_path / "timing.db", scope=scope) as memory:
            for line in lines:
                await memory.remember(line)
            queries = []
            original = SQLiteMemoryRepository.search

            async def observe(self, query, limit):
                queries.append(query.text)
                return await original(self, query, limit)

            monkeypatch.setattr(SQLiteMemoryRepository, "search", observe)
            with pytest.raises(ValueError, match="expansion"):
                await native.capture_native(
                    memory, cohort, "unsafe", joint_lookup=True, expand_query=True, **options
                )
            with pytest.raises(ValueError, match="original query"):
                await native.capture_native(
                    memory,
                    cohort,
                    "blank",
                    joint_lookup=True,
                    expand_query=True,
                    verify_full_scope=True,
                    **dict(options, query=" "),
                )
            for expand in (False, True):
                trace = await native.capture_native(
                    memory,
                    cohort,
                    "timed",
                    joint_lookup=True,
                    verify_full_scope=True,
                    expand_query=expand,
                    **options,
                )
                assert trace.recovered and trace.scope_checks == 2
                assert trace.searches == (1 if expand else 2)
                assert trace.wire_bytes <= 512 and trace.peak_bytes <= 256
            assert queries == ["garden", "identifier code", "garden identifier code"]

    asyncio.run(run())


async def train_timing(tmp_path):
    ids, locations = ("identifier", "code"), ("location", "site")
    training = []
    for family, schema, variant in (
        ("books", ids, "base"),
        ("theatre", ids, "rename"),
        ("airports", locations, "dense"),
        ("shops", locations, "dense"),
    ):
        scope, cohort = trial_family(family, train=True)
        opts, lines = fixture(family, *schema, variant)
        async with AgentMemory.local(tmp_path / (family + ".db"), scope=scope) as memory:
            for line in lines:
                await memory.remember(line)
            trial = await native.timing_trial(
                memory,
                cohort,
                family,
                revision=sha256(family.encode()).hexdigest(),
                **opts,
            )
            assert trial.succeeded == (variant != "dense")
            training.append(trial)
    pins = frozenset(t.revision_sha256 for t in training)
    skill = distill(tuple(training), target_tool=native.SEGMENTED, authorized=pins)
    assert len(skill.rules) == 1
    return tuple(training), pins, skill


def test_frozen_timing_vs_all_fixed_and_withdrawn(tmp_path):
    """The learned and always-early controls use identical execution code."""

    async def run():
        ids, locations = ("identifier", "code"), ("location", "site")
        training, pins, skill = await train_timing(tmp_path)
        enable = skill.fingerprint
        revoked = pins - {training[0].revision_sha256}
        for family in ("garden", "luggage", "museum", "aquarium"):
            scope, cohort = trial_family(family)
            for variant, schema in (
                ("base", ids),
                ("rename", ids),
                ("noise", ids),
                ("conflict", ids),
                ("dense", locations),
            ):
                case = family + variant
                opts, lines = fixture(family, *schema, variant)
                async with AgentMemory.local(tmp_path / (case + ".db"), scope=scope) as memory:
                    for line in lines:
                        await memory.remember(line)
                    arms = {}
                    for mode, enabled, authorized in (
                        ("learned", enable, pins),
                        ("disabled", None, pins),
                        ("withdrawn", enable, revoked),
                    ):
                        action, result = await native.transfer_timing(
                            memory,
                            cohort,
                            case,
                            skill=skill,
                            enabled_sha256=enabled,
                            authorized=authorized,
                            **opts,
                        )
                        assert action == (
                            "expand" if mode == "learned" and schema == ids else "defer"
                        )
                        arms[mode] = result
                    for name, guarded, expand, recheck in (
                        ("previous", False, False, False),
                        ("deferred", True, False, False),
                        ("early_keys", True, True, False),
                        ("early_query", True, True, True),
                    ):
                        arms[name] = await native.capture_native(
                            memory,
                            cohort,
                            case,
                            joint_lookup=True,
                            verify_full_scope=guarded,
                            expand_query=expand,
                            recheck_query=recheck,
                            **opts,
                        )
                    assert arms["disabled"] == arms["withdrawn"] == arms["deferred"]
                    assert arms["learned"] == arms["early_query" if schema == ids else "deferred"]
                    for name, t in arms.items():
                        assert t.trial is None and not t.truncated
                        assert t.wire_bytes <= 512 and t.peak_bytes <= 256
                        expected = variant != "conflict" and not (
                            name == "early_keys" and variant == "dense"
                        )
                        assert t.recovered is expected
                        print(
                            "TIMING",
                            case,
                            name,
                            int(t.recovered),
                            t.searches,
                            t.calls,
                            t.wire_bytes,
                            t.scope_checks,
                            flush=True,
                        )
                    if variant in ("base", "rename", "noise"):
                        assert arms["learned"].searches < arms["deferred"].searches
                    if variant == "dense":
                        assert arms["learned"].scope_checks < arms["early_query"].scope_checks
                        assert arms["learned"].wire_bytes < arms["early_query"].wire_bytes

    asyncio.run(run())


def test_reversed_density_and_veto_of_early_lookup(tmp_path):
    """No assumption that co-occurrence learned under one workload persists."""

    async def run():
        training, pins, skill = await train_timing(tmp_path)
        for family in ("boarding", "exhibit", "workshop", "dining"):
            scope, cohort = trial_family(family)
            for variant, schema in (
                ("dense", ("identifier", "code")),
                ("base", ("location", "site")),
            ):
                case = family + variant
                opts, lines = fixture(family, *schema, variant)
                async with AgentMemory.local(tmp_path / (case + ".db"), scope=scope) as memory:
                    for line in lines:
                        await memory.remember(line)
                    action, learned = await native.transfer_timing(
                        memory,
                        cohort,
                        case,
                        skill=skill,
                        enabled_sha256=skill.fingerprint,
                        authorized=pins,
                        **opts,
                    )
                    fixed = dict(joint_lookup=True, verify_full_scope=True, **opts)
                    deferred = await native.capture_native(memory, cohort, case, **fixed)
                    early = await native.capture_native(
                        memory, cohort, case, expand_query=True, recheck_query=True, **fixed
                    )
                    assert learned.recovered and deferred.recovered and early.recovered
                    if variant == "dense":
                        assert action == "expand" and learned.wire_bytes > deferred.wire_bytes
                    else:
                        assert action == "defer" and learned.searches > early.searches
                    for name, arm in (
                        ("learned", learned),
                        ("early", early),
                        ("deferred", deferred),
                    ):
                        print(
                            "SHIFT",
                            case,
                            name,
                            arm.searches,
                            arm.calls,
                            arm.wire_bytes,
                            arm.scope_checks,
                            flush=True,
                        )
        # A fresh consented source trace vetoes the costly route. Reversed
        # evaluation observations above never enter the replacement inventory.
        family = "concerts"
        scope, cohort = trial_family(family, train=True)
        opts, lines = fixture(family, "identifier", "code", "dense")
        async with AgentMemory.local(tmp_path / "veto.db", scope=scope) as memory:
            for line in lines:
                await memory.remember(line)
            veto = await native.timing_trial(
                memory,
                cohort,
                family,
                revision=sha256(family.encode()).hexdigest(),
                **opts,
            )
        assert not veto.succeeded
        replaced = distill(
            (*training, veto),
            target_tool=native.SEGMENTED,
            authorized=pins | {veto.revision_sha256},
        )
        assert replaced.rules == () and replaced.fingerprint != skill.fingerprint

    asyncio.run(run())


def test_expanded_request_rechecks_scope_at_delivery(tmp_path, monkeypatch):
    from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend

    async def run():
        _, pins, skill = await train_timing(tmp_path)
        scope, cohort = trial_family("warehouse")
        opts, lines = fixture("warehouse", "identifier", "code", "base")
        async with AgentMemory.local(tmp_path / "late.db", scope=scope) as memory:
            for line in lines:
                await memory.remember(line)
            finalize = SQLiteResearchBackend.finalize
            guards = []

            async def insert(self, contract, bundles, receipts, allowance):
                guards.append(len(bundles))
                if guards == [1, 1]:
                    await memory.remember("identifier = Amber")
                return await finalize(self, contract, bundles, receipts, allowance)

            monkeypatch.setattr(SQLiteResearchBackend, "finalize", insert)
            with pytest.raises(ValueError, match="evidence_changed_before_delivery"):
                await native.transfer_timing(
                    memory,
                    cohort,
                    "late",
                    skill=skill,
                    enabled_sha256=skill.fingerprint,
                    authorized=pins,
                    **opts,
                )
            assert guards == [1, 1]

    asyncio.run(run())
