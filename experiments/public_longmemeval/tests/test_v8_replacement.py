"""Replacement ablation counterexamples, not model quality tests."""
from experiments.public_longmemeval.v8_replacement import optimize


def unit(ids, terms, sid, rank):
    return frozenset(ids), frozenset(terms), sid, rank


def test_replace_redundant_window_at_full_budget():
    units = [unit("a", ["x"], "s", 3), unit("b", ["x"], "s", 2),
             unit("c", ["y"], "t", 1)]
    assert optimize("ab", dict(a=5,b=5,c=5), units, dict(x=1,y=1),
                    budget=10, limit=2, anchor="a") == frozenset("ac")


def test_replace_atomic_group_or_keep_original():
    units = [unit("a", ["x"], "s", 3), unit("bc", ["y"], "t", 2)]
    costs = dict(a=4,b=3,c=3,d=3,e=3)
    assert optimize("ade", costs, units, dict(x=1,y=1),
                    budget=10, limit=3, anchor="a") == frozenset("abc")
    assert optimize("ad", costs, units, dict(x=1,y=1),
                    budget=7, limit=2, anchor="a") == frozenset("ad")


def test_no_improvement_preserves_set():
    units = [unit("a", ["x"], "s", 3), unit("b", ["x"], "s", 2)]
    assert optimize("a", dict(a=5,b=5), units, dict(x=1),
                    budget=5, limit=1, anchor="a") == frozenset("a")
