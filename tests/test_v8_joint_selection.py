"""Cross-check joint selection against tiny exhaustive, label-free problems."""

from dataclasses import replace
from itertools import combinations
from random import Random

import pytest

from agent_memory.retrieval.joint_selection import JointCandidate, select_joint


def test_complete_cover_outranks_a_cheaper_partial_and_restores_source_order():
    rows = (
        JointCandidate("distraction", 0, 1, ("a",), excludes=("late",)),
        JointCandidate("late", 8, 3, ("b", "c"), rank=1),
        JointCandidate("pair", 4, 3, ("a", "b"), rank=2),
    )
    # The one-sided exclusion is binding even if declared by the later item.
    for reverse_edge in (False, True):
        if reverse_edge:
            rows = (replace(rows[0], excludes=()),
                    replace(rows[1], excludes=("distraction",)), rows[2])
        result = select_joint(rows, ("c", "b", "a"), budget=6)
        assert result.complete and result.exact
        assert result.keys == ("pair", "late")
        assert result.covered == ("c", "b", "a")
        assert result.cost == 6


def test_cheapest_prefix_cannot_discard_an_alternative_with_fewer_conflicts():
    rows = (
        JointCandidate("cheap", 1, 1, ("date",), excludes=("owner",)),
        JointCandidate("owner", 2, 1, ("owner",), rank=2),
        JointCandidate("other", 3, 2, ("date",), rank=1),
    )
    result = select_joint(rows, ("date", "owner"), budget=3)
    assert result.keys == ("owner", "other")
    assert result.complete and result.cost == 3 and result.exact
    partial = select_joint(rows, ("owner", "date", "reason"), budget=2)
    assert partial.keys == ("cheap",)
    assert partial.missing == ("owner", "reason")
    assert not partial.complete and partial.exact


def test_keep_an_expensive_prefix_when_it_saves_an_item_slot():
    rows = (
        JointCandidate("a", 0, 1, ("a",)),
        JointCandidate("b", 1, 1, ("b",)),
        JointCandidate("ab", 2, 3, ("a", "b")),
        JointCandidate("c", 3, 1, ("c",)),
    )
    needs = ("a", "b", "c")
    short = select_joint(rows, needs, budget=4, item_limit=2)
    assert short.keys == ("ab", "c") and short.cost == 4
    assert select_joint(rows, needs, budget=4).keys == ("a", "b", "c")


def test_rank_tie_break_is_deterministic_and_distinct_from_delivery_order():
    rows = (
        JointCandidate("z", 0, 2, ("a",), rank=2),
        JointCandidate("a", 4, 2, ("a",), rank=1),
        JointCandidate("b", 4, 2, ("a",), rank=1),
        JointCandidate("c", 1, 2, ("b",), rank=3),
    )
    result = select_joint(rows, ("a", "b"), budget=5)
    assert result.keys == ("c", "a")
    assert result == select_joint(rows[::-1], ("a", "b"), budget=5)
    one = JointCandidate("both", 5, 4, ("a", "b"), rank=9)
    assert select_joint((*rows, one), ("a", "b"), budget=5).keys == ("both",)


def test_a_beam_cut_never_claims_proven_infeasibility_or_optimality():
    rows = (JointCandidate("a", 1, 2, ("a",)), JointCandidate("ab", 2, 2, ("a", "b")))
    needs = ("a", "b")
    narrowed = select_joint(rows, needs, budget=2, state_limit=1)
    assert not narrowed.exact and narrowed.missing == ("b",)
    assert select_joint(rows, needs, budget=2).complete
    complete = select_joint(rows[::-1], needs, budget=4, state_limit=1)
    assert complete.complete and not complete.exact
    assert complete.cost <= 4


def test_zero_remaining_budget_and_empty_inputs_are_valid():
    row = JointCandidate("k", 0, 1, ("x",))
    for rows, budget, cap in (((row,), 0, 1), ((row,), 2, 0), ((), 2, 2)):
        result = select_joint(rows, ("x",), budget=budget, item_limit=cap)
        assert result.exact and not result.complete
        assert result.keys == result.covered == () and result.cost == 0
    done = select_joint((replace(row, covers=()),), (), budget=0)
    assert done.exact and done.complete and done.keys == ()


def _exhaustive(rows, needs, budget, item_limit):
    feasible = []
    for count in range(item_limit + 1):
        for subset in combinations(rows, count):
            cost = sum(c.cost for c in subset)
            keys = {c.key for c in subset}
            if cost > budget or any(keys.intersection(c.excludes) for c in subset):
                continue
            covered = {value for c in subset for value in c.covers}
            priority = sorted((c.rank, c.order, c.key) for c in subset)
            order = sorted((c.order, c.key) for c in subset)
            feasible.append((-len(covered), cost, count, priority, order, covered))
    _, cost, _, _, order, covered = min(feasible)
    return tuple(key for _, key in order), cost, tuple(k for k in needs if k not in covered)


def test_small_exact_instances_match_exhaustive_search():
    rng = Random(63)
    needs = ("a", "b", "c", "d", "e")
    for _ in range(100):
        names = tuple(str(i) for i in range(8))
        rows = tuple(JointCandidate(
            key, rng.randrange(4), rng.randint(1, 8),
            tuple(k for k in needs if rng.random() < 0.33),
            tuple(k for k in names if k != key and rng.random() < 0.12),
            rank=rng.randrange(3),
        ) for key in names)
        budget, limit = rng.randint(1, 15), rng.randint(1, len(rows))
        result = select_joint(rows, needs, budget=budget, item_limit=limit)
        assert result.exact
        assert (result.keys, result.cost, result.missing) == _exhaustive(
            rows, needs, budget, limit
        )


def test_large_frontier_is_bounded_and_marks_approximation():
    needs = tuple(map(str, range(16)))
    rows = tuple(JointCandidate(str(i), i, 1, (needs[i % 16],)) for i in range(256))
    got = select_joint(rows, needs, budget=16)
    assert got.complete and not got.exact and got.cost == 16 and got.keys == needs
    with pytest.raises(ValueError):
        select_joint((*rows, JointCandidate("extra", 1, 1, ())), needs, budget=16)


@pytest.mark.parametrize("changes", [
    {"cost": True}, {"cost": 0}, {"cost": -1}, {"cost": 2.0}, {"order": -1},
    {"key": " "}, {"key": "甲" * 43}, {"rank": False}, {"excludes": ("a",)},
    {"covers": ("x", "x")}, {"covers": ["x"]}, {"excludes": ("b", "b")},
])
def test_reject_invalid_candidates(changes):
    with pytest.raises(ValueError):
        replace(JointCandidate("a", 0, 1, ("x",)), **changes)


def test_reject_duplicate_keys_dangling_edges_and_invalid_limits():
    row = JointCandidate("a", 0, 1, ("x",))
    for rows, needs in (
        ((row, row), ("x",)), ((row,), ("x", "x")), ((row,), ("y",)),
        ((replace(row, excludes=("b",)),), ("x",)), ((), tuple(map(str, range(17)))),
        ([row], ("x",)), ((row,), ["x"]), ((None,), ("x",)),
    ):
        with pytest.raises(ValueError):
            select_joint(rows, needs, budget=1)
    for kwargs in (
        {"budget": -1}, {"budget": True}, {"item_limit": 257},
        {"state_limit": 0}, {"state_limit": 4097}, {"state_limit": 1.2},
    ):
        with pytest.raises(ValueError):
            select_joint((row,), ("x",), **{"budget": 1, **kwargs})
