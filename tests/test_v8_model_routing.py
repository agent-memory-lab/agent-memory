import asyncio
from dataclasses import replace

import pytest

from agent_memory.consolidation.extraction_rules import RuleBasedAtomAdapter
from agent_memory.domain import MemoryEvent, MemoryScope
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest, RouteUnavailable
from agent_memory.ports import Reranker
from agent_memory.providers import MetadataClaimExtractor, ReciprocalRankFusionReranker


async def read(contract, records, allowance):
    return records


class Embed:
    dimensions = 1

    async def embed(self, texts):
        return [[1.0] for _ in texts]


BINDING = ModelBinding(
    task="reader", adapter_id="a", endpoint="local", adapter=read,
    context_tokens=100, max_output_tokens=30, max_reasoning_tokens=10,
)
REQUEST = RouteRequest(
    task="reader", endpoint="local", authorized_ids=frozenset({"a", "b"}),
    input_tokens=70, output_tokens=20, reasoning_tokens=10,
)


def test_resolve_actual_ports_without_dispatch_or_cross_task_statistics():
    rules = RuleBasedAtomAdapter("user")
    ports = {
        "extractor": rules,
        "verifier": rules,
        "embedding": Embed(),
        "reranker": ReciprocalRankFusionReranker(),
        "reader": read,
    }
    router = ModelRouter([
        *(replace(BINDING, task=k, adapter=v) for k, v in ports.items()),
        replace(BINDING, task="extractor", adapter_id="b", adapter=MetadataClaimExtractor(),
                successes=1, samples=1),
    ])
    for task, adapter in ports.items():
        method = "generate_atoms" if task == "extractor" else None
        choice = router.resolve(replace(REQUEST, task=task, extract_method=method))
        assert choice.adapter is adapter
        assert choice.samples == 0 and choice.success_rate is None
    event = MemoryEvent(MemoryScope(tenant_id="test"), "user.message", "我住在杭州")
    atom = router.resolve(replace(REQUEST, task="extractor", extract_method="generate_atoms"))
    assert asyncio.run(atom.adapter.generate_atoms(event))[0]["value"] == "Hangzhou"
    flat = router.resolve(replace(REQUEST, task="extractor", extract_method="extract"))
    assert flat.adapter_id == "b"
    assert asyncio.run(flat.adapter.extract(event)) == ()
    assert asyncio.run(router.resolve(REQUEST).adapter(None, ("a",), None)) == ("a",)


def test_authorization_and_endpoint_are_hard_filters_even_on_failure():
    calls = []

    async def fail(*args):
        calls.append("local")
        raise TimeoutError

    local = replace(BINDING, adapter=fail)
    remote = replace(BINDING, adapter_id="b", endpoint="remote", successes=99, samples=100)
    router = ModelRouter([remote, local])
    choice = router.resolve(REQUEST)
    assert choice is local and not calls
    with pytest.raises(TimeoutError):
        asyncio.run(choice.adapter())
    assert calls == ["local"]
    for ids in (set(), {"b"}, {"unknown"}):
        with pytest.raises(RouteUnavailable):
            router.resolve(replace(REQUEST, authorized_ids=ids))
    assert router.resolve(replace(REQUEST, endpoint="remote")) is remote


@pytest.mark.parametrize("change", [
    dict(input_tokens=71), dict(input_tokens=20, output_tokens=21),
    dict(input_tokens=20, output_tokens=10, reasoning_tokens=11),
    dict(structured=True), dict(tools=True), dict(batch_size=2), dict(concurrency=2),
    dict(max_cost_microunits=0), dict(max_latency_ms=100), dict(min_count_mode="estimated"),
    dict(min_samples=1),
])
def test_each_constraint_filters_before_ranking(change):
    router = ModelRouter([BINDING])
    assert router.resolve(REQUEST) is BINDING
    with pytest.raises(RouteUnavailable):
        router.resolve(replace(REQUEST, **change))


def test_hard_limits_include_boundary_and_cost_does_not_override_accuracy():
    req = replace(REQUEST, max_cost_microunits=5, max_latency_ms=10, structured=True,
                  tools=True, min_count_mode="estimated", concurrency=2, batch_size=3)
    good = replace(BINDING, successes=9, samples=10, structured=True, tools=True,
                   max_batch=3, max_concurrency=2, cost_microunits=5, latency_ms=10,
                   count_mode="estimated")
    cheap = replace(good, adapter_id="b", cost_microunits=0, successes=89, samples=100)
    router = ModelRouter([cheap, good])
    assert router.resolve(req).success_rate == 0.9
    assert router.resolve(replace(req, max_cost_microunits=4)) is cheap
    assert router.resolve(replace(req, min_samples=11)) is cheap
    with pytest.raises(RouteUnavailable):
        router.resolve(replace(req, max_latency_ms=9))
    with pytest.raises(RouteUnavailable):
        router.resolve(replace(req, min_count_mode="exact"))


def test_ties_are_deterministic_and_missing_is_not_an_observed_zero():
    b = replace(BINDING, adapter_id="b")
    assert ModelRouter([b, BINDING]).resolve(REQUEST) is BINDING
    exact = replace(b, count_mode="exact")
    assert ModelRouter([BINDING, exact]).resolve(REQUEST) is exact
    zero = replace(BINDING, samples=10)
    assert ModelRouter([zero, exact]).resolve(REQUEST).success_rate == 0


@pytest.mark.parametrize("change", [
    dict(task="other"), dict(adapter=object()), dict(task="embedding", adapter=read),
    dict(structured=1), dict(samples=1, successes=2), dict(samples=-1),
    dict(cost_microunits=False), dict(latency_ms=float("nan")), dict(max_batch=0),
    dict(max_reasoning_tokens=31), dict(count_mode="assumed"),
])
def test_invalid_bindings_rejected(change):
    with pytest.raises(ValueError):
        replace(BINDING, **change)


def test_reject_duplicate_ids_protocol_stubs_and_malformed_requests():
    class Stub(Reranker):
        pass

    class Unversioned:
        async def generate_atoms(self, event):
            return ()

    with pytest.raises(ValueError):
        replace(BINDING, task="reranker", adapter=Stub())
    with pytest.raises(ValueError):
        replace(BINDING, task="extractor", adapter=Unversioned())
    with pytest.raises(ValueError):
        ModelRouter([BINDING, replace(BINDING, endpoint="other")])
    for params in (dict(authorized_ids="a"), dict(input_tokens=-1), dict(concurrency=True),
                   dict(endpoint=" "), dict(max_cost_microunits=-1), dict(extract_method="x")):
        with pytest.raises(ValueError):
            replace(REQUEST, **params)


def test_zero_cost_known_is_distinct_from_missing_and_empty_registry_is_unavailable():
    free = replace(BINDING, adapter_id="b", cost_microunits=0)
    assert ModelRouter([BINDING, free]).resolve(replace(REQUEST, max_cost_microunits=0)) is free
    with pytest.raises(RouteUnavailable):
        ModelRouter([]).resolve(REQUEST)


def test_reasoning_mode_and_reserve_are_checked_before_success_rates():
    fast = replace(BINDING, reasoning_mode="off")
    deep = replace(BINDING, adapter_id="b", reasoning_mode="required", successes=9, samples=10)
    router = ModelRouter([fast, deep])
    plain = replace(REQUEST, reasoning_tokens=0)
    assert router.resolve(plain) is fast
    assert router.resolve(REQUEST) is deep
    assert ModelRouter([BINDING]).resolve(plain) is BINDING  # optional
    with pytest.raises(RouteUnavailable):
        ModelRouter([deep]).resolve(plain)
    with pytest.raises(RouteUnavailable):
        ModelRouter([fast]).resolve(REQUEST)
    with pytest.raises(ValueError):
        replace(deep, max_reasoning_tokens=0)
    with pytest.raises(ValueError):
        replace(deep, reasoning_mode="auto")


def test_workload_scores_reverse_preference_without_transferring_permissions_or_samples():
    # Synthetic records exercise dispatch policy only.
    rows = [
        replace(BINDING, workload=workload, adapter_id=key, successes=score, samples=10)
        for workload, scores in (("fact_extraction", (9, 6)), ("temporal_resolution", (5, 8)))
        for key, score in zip(("a", "b"), scores, strict=True)
    ]
    conflict = replace(BINDING, workload="conflict_detection")
    router = ModelRouter([*rows, conflict])
    facts = replace(REQUEST, workload="fact_extraction")
    temporal = replace(REQUEST, workload="temporal_resolution")
    assert router.resolve(facts).adapter_id == "a"
    assert router.resolve(temporal).adapter_id == "b"
    assert router.resolve(replace(temporal, authorized_ids={"a"})).adapter_id == "a"
    assert router.resolve(replace(REQUEST, workload=conflict.workload)).success_rate is None
    with pytest.raises(RouteUnavailable):
        router.resolve(replace(REQUEST, workload=conflict.workload, min_samples=1))
    with pytest.raises(RouteUnavailable):
        router.resolve(REQUEST)
    with pytest.raises(RouteUnavailable):
        ModelRouter([BINDING]).resolve(facts)
    with pytest.raises(ValueError):
        ModelRouter([*rows, rows[0]])


@pytest.mark.parametrize("invalid", ["", " space", "line\nbreak", None, 1])
def test_workload_requires_a_nonempty_exact_identifier(invalid):
    for spec in (REQUEST, BINDING):
        with pytest.raises(ValueError):
            replace(spec, workload=invalid)
