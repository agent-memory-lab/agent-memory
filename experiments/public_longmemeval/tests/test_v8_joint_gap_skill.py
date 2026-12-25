"""Controlled native searches; no public corpus or answer labels."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryEvent
from agent_memory.evaluation.evidence import _digest
from experiments.public_longmemeval.v8_joint_gap_skill import (
    ACTIONS,
    FIELDS,
    SOURCES,
    TARGET,
    TRAIN,
    capture,
    exact_history,
    fit,
    preflight,
)
from experiments.public_longmemeval.v8_policy_replay import Cohort


async def panel(
    root, task, *, month, known=None, paired=(0, 1, 2), shift=0, alt=False, decide=None, case=None
):
    """Opaque source names. Every form mentions the entire schema, even pending fields."""
    case = case or task
    scope = MemoryScope("sandbox", user_id=task, session_id=case)
    cohort = Cohort(
        task, task, TARGET if month == 3 else TRAIN, datetime(2026, month, 1, tzinfo=UTC)
    )
    values = ("tuesday", "charlie", "library") if alt else ("monday", "oscar", "studio")

    def form(source, present):
        fields = [
            f"{f}={v if i in present else 'pending'}"
            for i, (f, v) in enumerate(zip(FIELDS, values, strict=True))
        ]
        return " ".join([source, task, *fields])

    lines = [form("briefing", {known})]
    for i, source in enumerate(SOURCES):
        index = (i + shift) % 3
        slots = {0, 1, 2} - {index} if i in paired else {index}
        lines.append(form(source, slots))
    events = tuple(
        MemoryEvent(
            scope,
            "agent.memory",
            line,
            id=_digest((case, i))[:32],
            occurred_at=cohort.at,
            ingested_at=cohort.at,
        )
        for i, line in enumerate(lines)
    )
    async with AgentMemory.local(root / (case + ".db"), scope=scope) as memory:
        for event in events:
            await memory.provider.ingest_event(event)
        pin = _digest((events, "approved/1")) if month < 3 else None
        return await capture(memory, cohort, case, revision=pin, decide=decide)


def _decide(policies, authorized, selected):
    def commit(obs):
        for name, skill in policies.items():
            selected[name] = skill.choose(
                obs, enabled_sha256=skill.fingerprint, authorized=authorized
            )

    return commit


def _cost(rows):
    arms = [a for p in rows for a in p.arms]
    return sum(a.searches for a in arms), sum(a.calls for a in arms)


def test_joint_gap_transfer_and_source_reversal(tmp_path):
    async def run():
        # Each source returns each field exactly three times, but different
        # pairs arrive together. No first-round two-gap states during fitting.
        training = tuple(
            [
                await panel(tmp_path, family, paired=paired, month=1)
                for family, paired in (
                    ("delivery", {0, 1}),
                    ("tutoring", {0, 2}),
                    ("concert", {1, 2}),
                    ("festival", {0}),
                    ("class", {1}),
                    ("match", {2}),
                )
            ]
        )
        pins = frozenset(p.revision for p in training)
        skill = fit(training, authorized=pins)
        freq = fit(training, authorized=pins, marginal=True)
        assert all(p.gaps == FIELDS for p in training)
        assert all(
            sum(f in p.outcome(s).gained for p in training) == 3 for s in SOURCES for f in FIELDS
        )
        assert len(skill.rules) == 3 and not freq.rules
        assert skill == fit(tuple(reversed(training)), authorized=pins)
        assert "oscar" not in repr(training) and "studio" not in repr(training)
        assert _cost(training)[0] == 60
        legacy_models = [(skill, pins)]
        with pytest.raises(ValueError, match="unauthorized"):
            fit(training, authorized=frozenset())
        with pytest.raises(ValueError, match="duplicate"):
            fit(training + training[:1], authorized=pins)
        with pytest.raises(ValueError, match="incomplete"):
            fit((replace(training[0], arms=training[0].arms[:-1]),), authorized=pins)
        with pytest.raises(ValueError, match="overlap"):
            preflight(training, training, authorized=pins)
        for shift in (0, 1):
            recent = tuple(
                [
                    await panel(
                        tmp_path, task, month=2, shift=shift, known=i, case=f"recent-{shift}-{i}"
                    )
                    for i, task in enumerate(("repair", "interview", "rehearsal"))
                ]
            )
            inventory = pins | frozenset(p.revision for p in recent)
            gated = preflight(training, recent, authorized=inventory)
            assert _cost(recent)[0] == 30
            assert len(gated.rules) == (0 if shift else 3)
            policies = {
                "frequency": freq,
                "exact": exact_history(training, authorized=pins),
                "learned": skill,
                "preflight": gated,
                "recent_exact": exact_history(training, recent=recent, authorized=inventory),
            }
            legacy_models.extend([(gated, inventory), (policies["recent_exact"], inventory)])
            totals = dict.fromkeys((*ACTIONS, *policies), 0)
            costs, sizes = totals.copy(), totals.copy()
            transfer = []
            for task in ("lecture", "shipment", "surgery"):
                for i in range(3):
                    chosen = {}
                    result = await panel(
                        tmp_path,
                        task,
                        known=i,
                        month=3,
                        shift=shift,
                        alt=task == "surgery",
                        case=f"{task}-{shift}-{i}",
                        decide=_decide(policies, inventory, chosen),
                    )
                    transfer.append(result)
                    # All three prefixes require different follow-ups in
                    # the same task. Values and family names are irrelevant.
                    assert chosen["learned"] == SOURCES[i]
                    assert chosen["preflight"] == ("joint" if shift else SOURCES[i])
                    assert chosen["recent_exact"] == SOURCES[(i - shift) % 3]
                    assert chosen["frequency"] == chosen["exact"] == "joint"
                    assert all(a.searches == 2 and a.calls <= 7 for a in result.arms)
                    for name in totals:
                        arm = result.outcome(chosen.get(name, name))
                        totals[name] += arm.gained == result.gaps
                        costs[name] += arm.calls
                        sizes[name] += arm.evidence_bytes
            assert [totals[s] for s in SOURCES] == [3, 3, 3]
            assert totals["learned"] == (0 if shift else 9)
            assert totals["preflight"] == (totals["joint"] if shift else 9)
            assert totals["recent_exact"] == 9
            assert costs["learned"] == costs["joint"] == 63
            print(
                "reversal",
                bool(shift),
                "complete",
                totals,
                "calls",
                costs,
                "bytes",
                sizes,
                "training",
                _cost(training),
                "preflight",
                _cost(recent),
                "all replay arms",
                _cost(transfer),
            )
            obs = transfer[0].observation
            for model in (skill, gated, policies["recent_exact"]):
                assert model.propose(obs, enabled_sha256=None, authorized=inventory) is None
                assert (
                    model.propose(
                        obs,
                        enabled_sha256=model.fingerprint,
                        authorized=inventory - {model.revisions[-1]},
                    )
                    is None
                )
                for stale in (
                    replace(obs, case_id=model.training_ids[0]),
                    replace(obs, prefix_sha256=model.prefixes[0]),
                    replace(obs, cohort=replace(obs.cohort, at=model.exposures[0].at)),
                    replace(obs, cohort=replace(obs.cohort, user_id=model.exposures[0].user_id)),
                    replace(obs, cohort=replace(obs.cohort, tool_version=TRAIN)),
                    replace(obs, cohort=replace(obs.cohort, task_family="delivery")),
                    replace(obs, allowed_actions=("joint",)),
                    replace(obs, memory_sha256=None),
                ):
                    assert (
                        model.propose(stale, enabled_sha256=model.fingerprint, authorized=inventory)
                        is None
                    )

        await _legacy_regression(tmp_path, legacy_models)

    asyncio.run(run())


async def _legacy_regression(root, models):
    """Replay all prior single-field cases, preserving their closed-scope guard."""
    from experiments.public_longmemeval.tests.test_v8_density_skill import cases
    from experiments.public_longmemeval.tests.test_v8_joint_timing import fixture, trial_family
    from experiments.public_longmemeval.v8_density_skill import density_action
    from experiments.public_longmemeval.v8_native_skill import _timing_observation

    rows = []
    for split, family, variant, fields in cases():
        scope, cohort = trial_family(family)
        case = family + variant
        opts, lines = fixture(family, *fields, variant)
        async with AgentMemory.local(root / (case + ".db"), scope=scope) as memory:
            for line in lines:
                await memory.remember(line)
            # Equivalent aliases are one fact. No approved form-source action
            # exists here. The old fixed policy retains all authority checks.
            obs = _timing_observation(memory, cohort, case, action="defer", **opts)
            for skill, pins in models:
                action = skill.propose(obs, enabled_sha256=skill.fingerprint, authorized=pins)
                assert action is None
            fallback = await density_action(memory, cohort, case, fixed=True, **opts)
            fixed = await density_action(memory, cohort, case, fixed=True, **opts)
            assert fallback == fixed
            assert fixed[1].recovered == (variant != "conflict")
            rows.append((split, fixed[1]))
    assert len(rows) == 28
    assert sum(t.recovered for _, t in rows) == 24
    assert sum(t.searches for _, t in rows) == 40
    assert sum(t.calls for _, t in rows) == 136
    for group in ("ordinary", "reversed"):
        traces = [t for split, t in rows if split == group]
        print(
            group,
            len(traces),
            sum(t.recovered for t in traces),
            sum(t.searches for t in traces),
            sum(t.calls for t in traces),
            sum(t.scope_checks for t in traces),
        )


def test_erased_failed_lookup_is_not_negative_feedback(tmp_path, monkeypatch):
    from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend

    async def run():
        scope = MemoryScope("sandbox", user_id="probe", session_id="probe")
        cohort = Cohort("probe", "probe", TRAIN, datetime(2026, 1, 1, tzinfo=UTC))
        async with AgentMemory.local(tmp_path / "erase.db", scope=scope) as memory:
            await memory.remember("briefing probe day=pending owner=pending place=pending")
            detail = await memory.remember("archive probe day=monday owner=pending place=pending")
            finalize = SQLiteResearchBackend.finalize
            guards = []

            async def erase(backend, contract, bundles, receipts, allowance):
                guards.append(len(bundles))
                if len(guards) == 3:
                    await memory.forget(memory_ids=(detail.event_id,), erase=True)
                return await finalize(backend, contract, bundles, receipts, allowance)

            monkeypatch.setattr(SQLiteResearchBackend, "finalize", erase)
            with pytest.raises(ValueError, match="stale negative"):
                await capture(memory, cohort, "erased", revision=_digest("rev"))
            assert guards == [1, 2, 2]

    asyncio.run(run())
