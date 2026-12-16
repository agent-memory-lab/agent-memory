import asyncio
import json
from dataclasses import replace
from hashlib import sha256
from itertools import combinations
from random import Random

import pytest
from test_v8_joint_packing import SCOPE, candidate

from agent_memory import AgentMemory
from agent_memory.domain import canonical_json
from agent_memory.retrieval.bundle import BundleBudget, pack_memory_bundle
from agent_memory.retrieval.evidence import SourceEvidence, SourceSpan
from agent_memory.retrieval.minimum_evidence import minimum_evidence


def source(key, text, start=0, end=None):
    return SourceEvidence(key, sha256(text.encode()).hexdigest(), len(text),
                          SourceSpan(start, len(text) if end is None else end))


def fixture(*texts):
    rows = tuple(candidate(i, text, .5) for i, text in enumerate(texts))
    bundle = pack_memory_bundle(SCOPE, rows).bundle
    return replace(bundle, retrieval_metadata={"delivery_guard": {"status": "validated"}})


def solve(bundle, premises, budget=4096, limit=8, **kw):
    return minimum_evidence(bundle, "规则？", premises, count_input=len,
                            input_budget=budget, item_limit=limit, **kw)


def test_atomic_exceptions_and_corrections_do_not_survive_partial_delivery(tmp_path):
    async def run():
        a, b = "Atlas opens Monday.", "Atlas correction: Friday only, except holidays."
        async with AgentMemory.local(tmp_path / "test.db", scope=SCOPE) as memory:
            first = await memory.observe(a)
            second = await memory.observe(b)
            need = (((source(first.event_id, a), source(second.event_id, b)),),)
            bundle = await memory.recall("Atlas")
            result = solve(bundle, need)
            assert result.status == "covered"
            assert [e["text"] for e in json.loads(result.prompt)["evidence"]] == [a, b]
            assert solve(bundle, need, limit=1).prompt is None
            assert solve(bundle, need, result.input_tokens - 1).status == "over_budget"
            assert solve(bundle, need, result.input_tokens) == result
            await memory.forget(memory_ids=[second.event_id], erase=True)
            stale = solve(await memory.recall("Atlas"), need)
            assert stale.status == "missing_premise" and stale.prompt is None

    asyncio.run(run())


def test_overlapping_quotes_and_late_bridge_fit_one_slot():
    text = "周一开放，节假日除外。无需交付的背景。"
    spans = [source("0", text, a, b) for a, b in [(0, 3), (6, 11), (2, 6)]]
    needs = tuple(((s,),) for s in spans)
    result = solve(fixture(text), needs, limit=1)
    quote, = json.loads(result.prompt)["evidence"]
    assert (quote["start"], quote["end"], quote["text"]) == (0, 11, text[:11])
    assert solve(fixture(text), needs[:2], limit=1).status == "over_budget"


def test_shared_support_beats_individually_cheapest_choices_and_rejects_stale():
    texts = ("alpha", "beta", "alpha and beta")
    bundle = fixture(*texts)
    a, b, both = (source(str(i), t) for i, t in enumerate(texts))
    needs = (((a,), (both,)), ((b,), (both,)))
    answer = solve(bundle, needs)
    assert [e["id"] for e in json.loads(answer.prompt)["evidence"]] == ["2"]
    assert solve(bundle, needs[::-1]) == answer
    assert solve(bundle, needs, search_limit=2).status == "search_limit"
    assert solve(bundle, (((replace(a, revision="0"*64),),),)).prompt is None
    with pytest.raises(RuntimeError):
        solve(replace(bundle, retrieval_metadata={}), needs)
    with pytest.raises(ValueError):
        solve(replace(bundle, citations=()), needs)
    with pytest.raises(ValueError):
        solve(bundle, (((replace(a, revision=None),),),))
    with pytest.raises(ValueError):
        minimum_evidence(bundle, "q", needs, count_input=lambda _: True,
                         input_budget=10, item_limit=2)


def test_randomized_minimum_matches_exhaustive_whole_event_subsets():
    rng = Random(42)
    texts = tuple("a" * 2**i for i in range(6))
    refs = [source(str(i), t) for i, t in enumerate(texts)]
    bundle = fixture(*texts)
    for _ in range(100):
        groups = [rng.sample(range(6), rng.randint(1, 4)) for _ in range(4)]
        needs = tuple(tuple((refs[i],) for i in g) for g in groups)
        budget, cap = rng.randint(135, 550), rng.randint(1, 4)
        costs = []
        for size in range(1, cap+1):
            for ids in combinations(range(6), size):
                if all(set(ids).intersection(group) for group in groups):
                    rows = [dict(id=str(i), revision=refs[i].revision, text=texts[i],
                                 start=0, end=len(texts[i])) for i in ids]
                    cost = len(canonical_json(dict(question="规则？", evidence=rows)))
                    if cost <= budget:
                        costs.append(cost)
        assert solve(bundle, needs, budget, cap).input_tokens == min(costs, default=None)


def test_reject_dependency_groups_and_boolean_limits():
    bundle = fixture("not open")
    ref = source("0", "not open")
    needs = (((ref,),),)
    with pytest.raises(ValueError):
        solve(replace(bundle, retrieval_metadata={
            **bundle.retrieval_metadata, "packing_dependency_groups": ({"id": 1},)
        }), needs)
    with pytest.raises(ValueError):
        solve(bundle, needs, budget=True)


def test_example_stays_within_budget_and_fails_closed(tmp_path):
    from examples.v8_minimum_evidence import run

    result = asyncio.run(run(tmp_path / "hours.db"))
    assert result["selected_estimate"] <= result["budget"] < result["whole_estimate"]
    assert result["after_erasure"] == "missing_premise"


def test_prepacked_budget_loss_is_not_reader_infeasibility():
    # Same candidate and premise: the whole event exceeds the first packing
    # cap, but the required short span fits the independent reader budget.
    phrase = "Atlas opens Friday."
    text = phrase + " filing history" * 30
    pool = (candidate(0, text, .5),)
    narrow = pack_memory_bundle(SCOPE, pool, budget=BundleBudget(max_tokens=64))
    assert narrow.trace.dropped_token_budget == 1
    wide = pack_memory_bundle(SCOPE, pool, budget=BundleBudget(max_tokens=1200))
    needs = (((source("0", text, 0, len(phrase)),),),)

    def guarded(packed):
        return replace(packed.bundle, retrieval_metadata={"delivery_guard": {"status": "validated"}})

    lost = solve(guarded(narrow), needs, budget=256)
    kept = solve(guarded(wide), needs, budget=256)
    assert lost.status == "missing_premise" and lost.prompt is None
    assert kept.status == "covered" and kept.input_tokens <= 256
    assert json.loads(kept.prompt)["evidence"][0]["text"] == phrase
