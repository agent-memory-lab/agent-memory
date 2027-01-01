"""Charge the density read separately, including its actual database traffic."""

import asyncio
from hashlib import sha256

from agent_memory import AgentMemory
from agent_memory.sqlite import SQLiteMemoryRepository
from experiments.public_longmemeval import v8_native_skill as native
from experiments.public_longmemeval.tests.test_v8_joint_timing import fixture, trial_family
from experiments.public_longmemeval.v8_density_skill import density_action, paired_density_trial
from experiments.public_longmemeval.v8_skill_replay import distill

IDS, LOC = ("identifier", "code"), ("location", "site")


async def freeze(tmp_path):
    rows = []
    for family, fields, variant in (
        ("railways", IDS, "base"),
        ("preschool", IDS, "rename"),
        ("sailing", LOC, "dense"),
        ("concert", LOC, "dense"),
    ):
        scope, cohort = trial_family(family, train=True)
        opts, lines = fixture(family, *fields, variant)
        revision = sha256(repr((scope, lines, opts)).encode()).hexdigest()
        async with AgentMemory.local(tmp_path / (family + ".db"), scope=scope) as memory:
            for line in lines:
                await memory.remember(line)
            rows.append(
                await paired_density_trial(memory, cohort, family, revision=revision, **opts)
            )
    pins = frozenset(a.revision_sha256 for a, _ in rows)
    schema, density = (
        distill(group, target_tool=native.SEGMENTED, authorized=pins)
        for group in zip(*rows, strict=True)
    )
    assert len(schema.rules) == len(density.rules) == 1
    assert schema.fingerprint != density.fingerprint
    return schema, density, pins, pins - {rows[0][0].revision_sha256}


def cases():
    for family in ("playground", "hotel", "academy", "ferry"):
        for variant, fields in (
            ("base", IDS),
            ("rename", IDS),
            ("noise", IDS),
            ("conflict", IDS),
            ("dense", LOC),
        ):
            yield "ordinary", family, variant, fields
    for family in ("station", "harbor", "hangar", "warehouse"):
        for variant, fields in (("base", LOC), ("dense", IDS)):
            yield "reversed", family, variant, fields


def test_density_vs_static_cross_field_and_revoked(tmp_path, monkeypatch):
    # Trace all statements after connection setup, including guard and gate
    # traffic. Do not store statement text, row contents or source identifiers.
    reads = [0, 0, 0]
    connect = SQLiteMemoryRepository._connect

    def traced(self):
        db = connect(self)
        reads[0] += 1

        def count(sql):
            reads[1] += 1
            reads[2] += "LIMIT 1 OFFSET 4)" in sql

        db.set_trace_callback(count)
        return db

    monkeypatch.setattr(SQLiteMemoryRepository, "_connect", traced)

    async def run():
        schema, density, pins, revoked = await freeze(tmp_path)
        print("DENSITY_TRAIN", *reads, flush=True)
        assert reads[2] == 4
        for split, family, variant, fields in cases():
            scope, cohort = trial_family(family)
            assert not any(
                cohort.user_id == x.user_id
                or cohort.task_family == x.task_family
                or cohort.tool_version == x.tool_version
                or cohort.at <= x.at
                for x in density.exposures
            )
            case = family + variant
            opts, lines = fixture(family, *fields, variant)
            async with AgentMemory.local(tmp_path / (case + ".db"), scope=scope) as memory:
                for line in lines:
                    await memory.remember(line)
                results, costs = {}, {}
                for name in (
                    "schema",
                    "density",
                    "fixed",
                    "disabled",
                    "withdrawn",
                    "deferred",
                    "early",
                ):
                    reads[:] = [0, 0, 0]
                    if name in ("deferred", "early"):
                        expand = name == "early"
                        action = "expand" if expand else "defer"
                        result = await native.capture_native(
                            memory,
                            cohort,
                            case,
                            joint_lookup=True,
                            verify_full_scope=True,
                            expand_query=expand,
                            recheck_query=expand,
                            **opts,
                        )
                    elif name == "fixed":
                        action, result = await density_action(
                            memory, cohort, case, fixed=True, **opts
                        )
                    else:
                        skill = schema if name == "schema" else density
                        dispatch = native.transfer_timing if name == "schema" else density_action
                        action, result = await dispatch(
                            memory,
                            cohort,
                            case,
                            skill=skill,
                            enabled_sha256=None if name == "disabled" else skill.fingerprint,
                            authorized=revoked if name == "withdrawn" else pins,
                            **opts,
                        )
                    assert result.recovered == (variant != "conflict")
                    assert (
                        not result.truncated
                        and result.wire_bytes <= 512
                        and result.peak_bytes <= 256
                    )
                    assert reads[2] == int(name in ("fixed", "density"))
                    results[name], costs[name] = (action, result), tuple(reads)
                    print(
                        "DENSITY",
                        split,
                        case,
                        name,
                        int(result.recovered),
                        result.searches,
                        result.calls,
                        result.wire_bytes,
                        result.scope_checks,
                        *reads,
                        flush=True,
                    )
                assert results["disabled"] == results["withdrawn"] == results["deferred"]
                assert results["density"] == results["fixed"]
                assert costs["density"] == costs["fixed"]
                expected = "defer" if variant == "dense" else "expand"
                assert results["density"][0] == expected
                assert results["schema"][0] == ("expand" if fields == IDS else "defer")

    asyncio.run(run())


def test_probe_boundary_and_late_conflict(tmp_path, monkeypatch):
    from experiments.public_longmemeval import v8_density_skill as gate

    async def run():
        _, density, pins, _ = await freeze(tmp_path)
        scope, cohort = trial_family("river")
        other, _ = trial_family("unrelated")
        path = tmp_path / "overlap.db"
        async with AgentMemory.local(path, scope=other) as foreign:
            for i in range(5):
                await foreign.remember("unrelated briefing " + str(i))
        async with AgentMemory.local(path, scope=scope) as memory:
            opts, lines = fixture("river", *IDS, "base")
            for line in lines + ["river briefing 1", "river briefing 2"]:
                await memory.remember(line)
            assert not await gate._over_limit(memory, cohort)
            probe = gate._over_limit

            async def stale(memory, cohort):
                old = await probe(memory, cohort)
                await memory.remember("identifier = Blue")
                return old

            monkeypatch.setattr(gate, "_over_limit", stale)
            action, result = await density_action(
                memory,
                cohort,
                "stale",
                skill=density,
                enabled_sha256=density.fingerprint,
                authorized=pins,
                **opts,
            )
            assert await probe(memory, cohort)
            assert action == "expand" and not result.recovered

    asyncio.run(run())
