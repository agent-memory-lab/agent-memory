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


def test_trace_is_opt_in_and_uses_only_pool_ordinals():
    costs = {"private-a": 5, "private-b": 5, "private-c": 5}
    units = [unit(["private-a"], ["x"], "secret-session", 3),
             unit(["private-b"], ["x"], "secret-session", 2),
             unit(["private-c"], ["y"], "other-session", 1)]
    args = (["private-a", "private-b"], costs, units, dict(x=1, y=1))
    trace = {}
    assert optimize(*args, budget=10, limit=2, anchor="private-a", trace=trace) == optimize(
        *args, budget=10, limit=2, anchor="private-a")
    assert trace == dict(pool_size=3, budget=10, limit=2, anchor=0, initial=[0, 1],
                         initial_score=[1, 3, -10],
                         steps=[dict(removed=[1], added=[2], score=[2, 4, -10])],
                         final=[0, 2], stop="no_strict_improvement")
