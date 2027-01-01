"""Synthetic SQLite transfer only. No public corpus, model, or production switches.

Replay every pair of preflight and target source rotations. Two complete
training-time probes expose source co-occurrence but no target two-gap
states. Decisions commit on the first guarded read. Score the selected arm
only after the native capture has recorded all five counterfactuals.
"""
import asyncio
from collections import Counter, defaultdict
from dataclasses import replace
from itertools import combinations

from agent_memory.evaluation.evidence import _digest
from experiments.public_longmemeval.tests.test_v8_joint_gap_skill import panel
from experiments.public_longmemeval.v8_joint_gap_skill import (
    ACTIONS, FIELDS, SOURCES, _state, exact_history, fit, preflight,
)


def _projection(recent, pins):
    """Same-information control, direct intersection of two recent observations."""
    control = fit(recent, authorized=pins)
    rules = []
    for gaps in combinations(FIELDS, 2):
        # The two native probes actually queried each source. Never project
        # 'literal': its query depends on which gaps the host reports.
        good = [s for s in SOURCES if all(set(gaps) <= set(p.outcome(s).gained) for p in recent)]
        if len(good) == 1:
            key = _state(recent[0].domain, gaps), tuple(sorted(ACTIONS))
            rules.append((key, good[0]))
    return replace(control, rules=tuple(rules), trials_sha256=_digest(("intersection/1", recent)))


def _freeze(training, recent):
    inventory = frozenset(p.revision for p in training + recent)
    policies = {
        "old": fit(training, authorized=inventory),
        "pooled": fit(training + recent, authorized=inventory),
        "preflight": preflight(training, recent, authorized=inventory),
        "exact": exact_history(training, recent=recent, authorized=inventory),
        "recent": fit(recent, authorized=inventory),
        "intersection": _projection(recent, inventory),
    }
    return policies, inventory


def _account(rows):
    arms = [a for p in rows for a in p.arms]
    return {
        "searches": sum(a.searches for a in arms),
        "calls": sum(a.calls for a in arms),
        "bytes": sum(a.evidence_bytes for a in arms),
    }


async def run(root):
    training = tuple([
        await panel(root, "seed" + str(i), month=1, paired=mask)
        for i, mask in enumerate(((0, 1), (0, 2), (1, 2), (0,), (1,), (2,)))
    ])
    snapshots = []
    ties = []
    for rotation in range(3):
        recent = tuple([
            await panel(root, "probe" + str(i), case=f"probe-{rotation}-{i}",
                        month=2, shift=rotation, alt=bool(i))
            for i in range(2)
        ])
        assert all(p.gaps == FIELDS for p in training + recent)
        policies, pins = _freeze(training, recent)
        # A joint query can accidentally hit the same source twice. The
        # default estimator rejects ties and then falls back to joint.
        matched = [
            s for s in SOURCES
            if all(p.outcome("joint").gained == p.outcome(s).gained for p in recent)
        ]
        ties.append(len(matched))
        assert len(policies["recent"].rules) + len(matched) == len(FIELDS)
        snapshots.append((policies, pins, recent))
    # Freeze all policies and authorizations before generating any targets.
    cohort = defaultdict(Counter)
    costs = Counter()
    cost_all = Counter()
    prefixes = set()
    for rotation, (policies, pins, _) in enumerate(snapshots):
        for shift in range(3):
            for family in ("inspection", "packing"):
                for known in range(3):
                    picked = {}

                    def commit(obs):
                        assert not picked
                        assert obs.prefix_sha256 not in prefixes
                        prefixes.add(obs.prefix_sha256)
                        picked["joint"] = obs.baseline
                        for name, policy in policies.items():
                            picked[name] = policy.choose(
                                obs, enabled_sha256=policy.fingerprint, authorized=pins
                            )
                            assert policy.propose(
                                obs, enabled_sha256=policy.fingerprint,
                                authorized=pins - {policy.revisions[-1]},
                            ) is None

                    # The callback only consumes a first-round observation.
                    # Family, known index and simulated rotation never enter a rule.
                    row = await panel(
                        root, family, month=3, known=known, shift=shift, alt=family == "packing",
                        case=f"target-{len(prefixes):03d}", decide=commit,
                    )
                    assert row.revision is None and len(row.gaps) == 2
                    assert len(picked) == len(policies) + 1
                    success = {}
                    for name, action in picked.items():
                        arm = row.outcome(action)
                        assert arm.searches == 2 and arm.calls <= 7
                        success[name] = arm.gained == row.gaps
                        costs[name + "_calls"] += arm.calls
                        costs[name + "_bytes"] += arm.evidence_bytes
                    cost_all.update(_account((row,)))
                    section = "stable" if rotation == shift else "post_probe_shift"
                    for group in (section, "all"):
                        stats = cohort[group]
                        stats["n"] += 1
                        stats.update(success)
                        for ref in ("joint", "old", "intersection", "preflight"):
                            diff = int(success["recent"]) - int(success[ref])
                            stats["gain_vs_" + ref] += int(diff > 0)
                            stats["loss_vs_" + ref] += int(diff < 0)
    assert len(prefixes) == 54
    return {
        "probe_source_joint_ties": ties,
        "groups": {k: dict(v) for k, v in cohort.items()},
        "decisions": dict(costs), "all_target_arms": dict(cost_all),
        "training": _account(training),
        "per_rotation_probe": [_account(rows) for _, _, rows in snapshots],
    }


def test_sparse_drift(tmp_path):
    import json
    result = asyncio.run(run(tmp_path))
    print(json.dumps(result, sort_keys=True))
    groups = result["groups"]
    assert groups["stable"]["n"] == 18
    assert groups["post_probe_shift"]["n"] == 36
    # Direct projection resolves every stable mapping. An unannounced
    # source rotation makes the one-shot state insufficient to adapt.
    assert groups["stable"]["intersection"] == 18
    assert groups["post_probe_shift"]["intersection"] == 0
    ties = sum(result["probe_source_joint_ties"])
    assert groups["stable"]["recent"] >= 18 - 2 * ties
    assert groups["post_probe_shift"]["recent"] <= 4 * ties
    # Every silent shift has a stable counterpart with the same
    # observable canonical state. Expect both gains and regressions.
    assert groups["stable"]["gain_vs_old"] > 0
    assert groups["post_probe_shift"]["loss_vs_old"] > 0
    for ref in ("old", "intersection", "joint", "preflight"):
        stats = groups["all"]
        assert stats["gain_vs_" + ref] - stats["loss_vs_" + ref] == (
            stats["recent"] - stats[ref]
        )
