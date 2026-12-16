from dataclasses import replace

import pytest

from test_v8_joint_packing import candidate, SCOPE
from agent_memory.retrieval.bundle import BundleBudget, pack_memory_bundle
from agent_memory.retrieval.joint_packing import JointFocus


def hit(i, text, method="lexical", rank=None):
    return replace(candidate(i, text, 1 / i), method_ranks=((method, rank or i),))


def packed(rows, focus, slots=5):
    return pack_memory_bundle(SCOPE, tuple(rows), joint_focus=focus,
                              budget=BundleBudget(max_items=slots)).bundle


def test_no_backfill_after_full_cover_and_keep_semantic_winner():
    pool = [hit(1, "park"), hit(2, "park on the north side"),
            hit(3, "garden", "semantic", 1), hit(4, "museum")]
    focus = JointFocus((("park",), ("museum",)), compact=True)
    result = packed(pool, focus)
    assert [x.id for x in result.relevant_memories] == ["1", "3", "4"]
    assert result.retrieval_metadata["joint_pruned"] == 1
    assert len(packed(pool, replace(focus, compact=False)).citations) == 4


@pytest.mark.parametrize("modifier", ["except Sundays", "not Monday", "changed since May",
                                      "Correction: Wednesday", "更正为周三"])
def test_preserve_qualified_event(modifier):
    pool = [hit(1, "park"), hit(2, "park map"), hit(3, "park " + modifier)]
    result = packed(pool, JointFocus((("park",),), compact=True))
    assert [x.id for x in result.relevant_memories] == ["1", "3"]


def test_missing_explicit_condition_or_unmatched_query_never_stops():
    pool = [hit(1, "lake"), hit(2, "river")]
    for focus in (JointFocus((("river",), ("sea",)), compact=True),
                  JointFocus.from_query("forest"), JointFocus.from_query("???")):
        assert len(packed(pool, focus).citations) == 2
    assert JointFocus.from_query(" ".join("term" + str(i) for i in range(13))) is None
