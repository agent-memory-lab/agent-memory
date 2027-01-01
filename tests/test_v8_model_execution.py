"""No network: call existing SQLite, rules, ranking and Reader ports."""

import asyncio
from dataclasses import replace

import pytest

from agent_memory import AgentMemory, PredicateSpec, RuleBasedAtomAdapter
from agent_memory.consolidation.extraction_modes import ExtractionPolicy
from agent_memory.domain import SourceAuthority
from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest, RouteUnavailable
from agent_memory.providers import ReciprocalRankFusionReranker
from agent_memory.retrieval.evidence_research_contracts import CallAllowance, ReaderAssessment


def binding(task, adapter, **kwargs):
    return ModelBinding(
        adapter_id="one", endpoint="local", task=task, adapter=adapter,
        context_tokens=512, max_output_tokens=128, max_batch=8, **kwargs,
    )


def request(task, **kwargs):
    return RouteRequest(
        task=task, endpoint="local", authorized_ids={"one", "two"},
        input_tokens=384, output_tokens=128, **kwargs,
    )


async def grant(binding, request, args):
    return True


def runtime(*bindings, authorize=grant, count=6):
    return ModelRuntime(ModelRouter(bindings), authorize=authorize, count_input=lambda b, a: count)


def test_observe_and_recall_use_selected_ports_and_live_authority(tmp_path):
    async def run():
        calls = []
        allowed = True

        async def authorize(selected, route, args):
            calls.append((route.task, selected.adapter_id))
            assert args[0].scope == memory.scope
            return allowed

        rules = RuleBasedAtomAdapter("actor")
        rank = binding("reranker", ReciprocalRankFusionReranker())
        better = replace(rank, adapter_id="two", samples=5, successes=4)
        rt = runtime(
            binding("extractor", rules), binding("verifier", rules), rank, better,
            authorize=authorize,
        )
        policy = ExtractionPolicy([PredicateSpec("home_city")], mode="guided")
        authority = SourceAuthority("login", subjects=("actor",), predicates=("home_city",))
        pipeline = policy.pipeline(
            rt.bind(request("extractor", extract_method="generate_atoms")),
            rt.bind(request("verifier")),
        )
        reranker = rt.bind(request("reranker", batch_size=8))
        async with AgentMemory.local(tmp_path / "routes.db", reranker=reranker) as memory:
            admitted = await memory.observe(
                "我住在杭州", pipeline=pipeline, policy=policy, authority=authority,
                idempotency_key="home",
            )
            assert [d.action for d in admitted.decisions] == ["ACCEPT"]
            await memory.observe("A private cobalt note.")
            assert (await memory.recall("cobalt")).citations
            assert calls == [("extractor", "one"), ("verifier", "one"), ("reranker", "two")]
            allowed = False
            with pytest.raises(PermissionError):
                await memory.recall("cobalt")
            assert calls[-1] == ("reranker", "two")
            assert [r.outcome for r in rt.receipts] == ["completed"] * 3 + ["rejected"]
            assert "cobalt" not in repr(rt.receipts)

    asyncio.run(run())


class Embed:
    dimensions = 1

    def __init__(self):
        self.calls = []

    async def embed(self, texts):
        self.calls.append(tuple(texts))
        return [[1.0] for _ in texts]


@pytest.mark.parametrize("count", [True, -1, 385, None, 3.5])
def test_count_is_required_for_actual_input_and_fails_before_dispatch(count):
    adapter = Embed()
    rt = runtime(binding("embedding", adapter), count=count)
    with pytest.raises(ValueError, match="input"):
        asyncio.run(rt.bind(request("embedding")).embed(["x"]))
    assert not adapter.calls


def test_snapshot_batch_capacity_and_adapter_drift():
    async def run():
        adapter, texts = Embed(), ["original"]

        async def authorize(binding, req, args):
            texts[0] = "changed"
            return True

        rt = runtime(binding("embedding", adapter), authorize=authorize, count=384)
        port = rt.bind(request("embedding"))
        await port.embed(texts)
        assert adapter.calls == [("original",)]
        with pytest.raises(ValueError, match="batch"):
            await port.embed_for_retrieval("query", ("doc",))
        adapter.dimensions = 2
        with pytest.raises(RouteUnavailable):
            await port.embed(["x"])
        assert len(adapter.calls) == 1

    asyncio.run(run())


def test_overload_cancellation_timeout_and_no_implicit_retry():
    async def run():
        started = asyncio.Event()

        class Blocked(Embed):
            async def embed(self, texts):
                self.calls.append(tuple(texts))
                started.set()
                await asyncio.Future()

        slow, other = Blocked(), Embed()
        a = binding("embedding", slow, latency_ms=1)
        rt = runtime(a, replace(a, adapter_id="two", adapter=other))
        req = request("embedding")
        running = asyncio.create_task(rt.bind(req).embed(["x"]))
        await asyncio.wait_for(started.wait(), timeout=2)
        with pytest.raises(RouteUnavailable):
            await rt.bind(req).embed(["y"])
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        with pytest.raises(TimeoutError):
            await rt.bind(replace(req, max_latency_ms=20)).embed(["z"])
        assert slow.calls == [("x",), ("z",)]
        assert other.calls == []
        assert [r.outcome for r in rt.receipts] == ["rejected", "cancelled", "timed_out"]

    asyncio.run(run())


def test_reader_caps_the_original_allowance_and_rejects_excess_usage():
    observed = []

    async def read(contract, records, allowance):
        observed.append(allowance)
        return ReaderAssessment("ok", model_calls=1, input_tokens=384, output_tokens=128)

    read.input_overhead_bytes = 83
    rt = runtime(binding("reader", read))
    reader = rt.bind(request("reader"))
    assert reader.input_overhead_bytes == 83
    allowance = CallAllowance("call", 400, 200, 1, 100)
    assert asyncio.run(reader(None, (), allowance)).answer == "ok"
    assert observed[0].max_output_tokens == 128 and allowance.max_output_tokens == 200
    with pytest.raises(ValueError, match="usage"):
        asyncio.run(reader(None, (), replace(allowance, max_output_tokens=127)))
    with pytest.raises(ValueError, match="accounted"):
        asyncio.run(reader(None, (), replace(allowance, max_model_calls=0)))
    assert len(observed) == 2 and rt.receipts[-1].outcome == "failed"


def test_guarded_optional_ports_and_atom_version_fence():
    from agent_memory.domain import MemoryEvent, MemoryScope
    from agent_memory.providers import MetadataClaimExtractor

    class Generator:
        version = "original"

        async def processing_snapshot(self, event):
            return event.id

        async def generate_atoms(self, event):
            self.version = "changed"
            return ()

    event = MemoryEvent(MemoryScope("t"), "message", "hello")
    rt = runtime(binding("extractor", Generator()))
    with pytest.raises(ValueError, match="explicit"):
        rt.bind(request("extractor"))
    generator = rt.bind(request("extractor", extract_method="generate_atoms"))
    assert asyncio.run(generator.processing_snapshot(event)) == event.id
    with pytest.raises(RouteUnavailable, match="during"):
        asyncio.run(generator.generate_atoms(event))
    assert rt.receipts[-1].outcome == "failed"
    claims = runtime(binding("extractor", MetadataClaimExtractor()))
    port = claims.bind(request("extractor", extract_method="extract"))
    assert asyncio.run(port.extract_with_report(event)).drafts == ()
    assert claims.receipts[-1].outcome == "completed"


def test_reader_no_budget_no_dispatch_and_undeclared_usage_is_rejected():
    calls = []

    async def read(contract, records, allowance):
        calls.append(allowance)
        return ReaderAssessment("missing accounting")

    rt = runtime(binding("reader", read))
    port = rt.bind(request("reader"))
    allowed = CallAllowance("call", 400, 200, 1, 100)
    with pytest.raises(TimeoutError):
        asyncio.run(port(None, (), replace(allowed, remaining_ms=0)))
    with pytest.raises(ValueError, match="input"):
        asyncio.run(port(None, (), replace(allowed, input_tokens=5)))
    with pytest.raises(ValueError, match="accounted"):
        asyncio.run(port(None, (), replace(allowed, max_model_calls=True)))
    assert not calls
    with pytest.raises(ValueError, match="accounted"):
        asyncio.run(port(None, (), allowed))
    assert len(calls) == 1
