"""Complete reader prompt budgeting around the existing final guard."""

import asyncio
from dataclasses import replace
from hashlib import sha256

import pytest
from test_atom_admission import at, store  # noqa: F401
from test_pipeline_delivery_guard import add_fact, bundle

from agent_memory import AgentMemory, ForgetRequest, MemoryLimits, MemoryScope, build_local_kernel
from agent_memory.chat import ModelCapabilities, ModelProfile
from agent_memory.reader import ReaderProfile
from agent_memory.retrieval.delivery_guard import bundle_values
from agent_memory.retrieval.model_contracts import ModelError
from agent_memory.retrieval.packing import token_estimate

PROFILE = ModelProfile(
    "ollama", "http://localhost", "sample", ModelCapabilities(True), 4096, 256, "chars/1", "tools/1"
)


def render(question, memory):
    content = "" if memory is None else "|".join(item.text for item in bundle_values(memory))
    refs = "" if memory is None else "|".join(c.memory_id for c in memory.citations)
    return f"system:answer\ntools:search\nuser:{question}\nmemory:{content}\nrefs:{refs}\nassistant:"


def exact(renderer=render, profile=PROFILE):
    return ReaderProfile(profile, renderer, len, lambda p, counter: p == profile and counter is len)


@pytest.mark.parametrize("historical", [False, True])
def test_complete_reader_receipt_on_both_backends(store, historical):
    async def run():
        async with store() as (_, kernel, scope, clock):
            await add_fact(kernel, scope)
            clock[0] = at(2)
            memory = await AgentMemory(kernel, scope).initialize()
            result = await memory.recall("meeting", reader_profile=exact(), known_at=at(1) if historical else None)
            metadata = result.retrieval_metadata
            assert metadata["delivery_guard"]["status"] == "validated"
            assert metadata["token_count_mode"] == "exact"
            receipt = metadata["reader_budget"]
            packet = render("meeting", result)
            assert "Harbor Hall" in packet
            assert "Harbor Hall" not in str(receipt) and "meeting" not in str(receipt)
            assert receipt["base_tokens"] == len(render("meeting", None))
            assert receipt["memory_budget"] == 4096 - receipt["base_tokens"] - 256 > 1200
            assert receipt["input_tokens"] == len(packet)
            assert receipt["reserved_output_tokens"] == 256
            assert receipt["payload_sha256"] == sha256(packet.encode()).hexdigest()

    asyncio.run(run())


def test_pipeline_revocation_filters_before_reader(store):
    async def run():
        async with store() as (_, kernel, scope, clock):
            _, claim_id = await add_fact(kernel, scope)
            clock[0] = at(2)
            seen = []

            class Pipeline:
                async def retrieve(self, query, state):
                    assert claim_id in {c.id for c in state}
                    await kernel.forget(ForgetRequest(scope, (claim_id,)))
                    return bundle(kernel, state=state)

            def observe(question, result):
                packet = render(question, result)
                seen.append(packet)
                if result is not None:
                    result.retrieval_metadata["delivery_guard"]["status"] = "tampered"
                return packet

            memory = await AgentMemory(kernel, scope, recall_pipeline=Pipeline(), reader_profile=exact(observe)).initialize()
            answer = await memory.recall("meeting")
            assert seen == [render("meeting", None)] * 2
            assert not answer.current_state
            assert answer.retrieval_metadata["delivery_guard"]["status"] == "validated"
            assert answer.retrieval_metadata["delivery_guard"]["removed_count"] == 1

    asyncio.run(run())


class Provider:
    def __init__(self, result, tmp_path):
        self.queries = []
        self.result = result
        self.kernel = build_local_kernel(tmp_path / "provider.db")

    def __getattr__(self, name):
        return getattr(self.kernel, name)

    async def initialize(self):
        pass

    async def retrieve(self, query):
        self.queries.append(query)
        return self.result


def test_no_guard_no_final_render_and_preserve_default_cap(tmp_path):
    from agent_memory.domain import MemoryBundle, MemoryCapabilities

    async def run():
        unverified = MemoryBundle((), (), (), (), (), 0, {}, MemoryCapabilities())
        provider = Provider(unverified, tmp_path)
        memory = await AgentMemory(provider, MemoryScope("budget")).initialize()
        assert await memory.recall("Q", token_budget=9999) is unverified
        assert provider.queries[0].token_budget == 1200
        seen = []
        reader = exact(lambda q, b: seen.append(b) or render(q, b))
        with pytest.raises(RuntimeError, match="required final delivery guard"):
            await memory.recall("Q", reader_profile=reader)
        assert seen == [None]
        assert provider.queries[1].token_budget == 4096 - 256 - len(render("Q", None))

    asyncio.run(run())


def test_insufficient_window_before_retrieval_and_drift(tmp_path):
    async def run():
        provider = Provider(None, tmp_path)
        memory = await AgentMemory(provider, MemoryScope("budget")).initialize()
        too_small = replace(PROFILE, context_tokens=256 + len(render("Q", None)) + 63)
        with pytest.raises(ModelError, match="insufficient_reader_budget"):
            await memory.recall("Q", reader_profile=exact(profile=too_small))
        for cap in (0, 63, -1, False, 64.0):
            with pytest.raises(ModelError):
                await memory.recall("Q", reader_profile=exact(), token_budget=cap)
        answers = iter([True, False])
        reader = ReaderProfile(PROFILE, render, len, lambda *_: next(answers))
        with pytest.raises(ModelError, match="binding_unapproved"):
            await memory.recall("Q", reader_profile=reader)
        assert not provider.queries

    asyncio.run(run())


def test_local_explicit_limits_and_final_overflow_no_retry(tmp_path):
    async def run():
        calls = []

        def controlled(question, result):
            calls.append(result is None)
            return "q" if result is None else "q" + "e" * 128

        async with AgentMemory.local(tmp_path / "reader.db", reader_profile=exact(controlled),
                                     limits=MemoryLimits(max_context_tokens=128)) as memory:
            result = await memory.recall("Q", token_budget=9999)
            assert result.retrieval_metadata["reader_budget"]["memory_budget"] == 128
            with pytest.raises(ModelError, match="reader_input_token_budget_exceeded"):
                await memory.recall("Q", token_budget=127)
            assert calls == [True, False, True, False]
            result = await memory.recall("Q", reader_profile=exact(), token_budget=64)
            assert result.retrieval_metadata["reader_budget"]["memory_budget"] == 64

    asyncio.run(run())


def test_estimation_requires_opt_in(tmp_path):
    with pytest.raises(ModelError, match="exact_token_counter_required"):
        ReaderProfile(PROFILE, render)
    with pytest.raises(ModelError, match="verifier_required"):
        ReaderProfile(PROFILE, render, len)

    async def run():
        async with AgentMemory.local(tmp_path / "estimate.db") as memory:
            result = await memory.recall("问题", reader_profile=ReaderProfile(PROFILE, render, allow_estimate=True))
            meta = result.retrieval_metadata
            assert meta["token_count_mode"] == "estimated"
            assert meta["reader_budget"]["input_tokens"] == token_estimate(render("问题", result))

    asyncio.run(run())


def test_callback_failure_and_byte_limit_are_redacted():
    reader = exact(lambda *_: (_ for _ in ()).throw(ValueError("sensitive prompt")))
    with pytest.raises(ModelError, match="^reader_render_failed$"):
        reader.budget("private", None, None)
    with pytest.raises(ModelError, match="reader_input_byte_budget_exceeded"):
        exact(lambda *_: "中" * 8, replace(PROFILE, max_input_bytes=16)).budget("Q", None, None)


def test_reject_unadvertised_guard_before_reading(tmp_path):
    async def run():
        provider = Provider(None, tmp_path)
        manifest = provider.manifest()
        provider.manifest = lambda: replace(
            manifest, capabilities=replace(manifest.capabilities, final_delivery_guard=False),
        )
        memory = await AgentMemory(provider, MemoryScope("budget")).initialize()
        with pytest.raises(ValueError, match="required final delivery guard"):
            await memory.recall("Q", reader_profile=exact())
        assert not provider.queries

    asyncio.run(run())


@pytest.mark.parametrize("count_receipt", [True, False])
def test_preserve_existing_lossless_wire_budget(tmp_path, count_receipt):
    from agent_memory.retrieval.lossless_packing import LosslessBudget

    def measure(result):
        return 100 + (25 if count_receipt and "reader_budget" in result.retrieval_metadata else 0)

    async def run():
        budget = LosslessBudget(lambda state, items: 100, "custom", count_bundle=measure)
        async with AgentMemory.local(tmp_path / "wire.db", lossless_packing_budget=budget,
                                      reader_profile=exact()) as memory:
            if count_receipt:
                with pytest.raises(ModelError, match="reader_budget_recount_mismatch"):
                    await memory.recall("Q")
            else:
                result = await memory.recall("Q")
                assert result.token_estimate == measure(result)
                assert result.retrieval_metadata["reader_budget"]["input_tokens"] == len(render("Q", result))

    asyncio.run(run())
