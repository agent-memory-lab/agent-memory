"""Ordinary writes through two wire formats. Only the transport is synthetic."""

import asyncio
import json
from dataclasses import replace

import pytest
from test_atom_admission import at, store  # noqa: F401

from agent_memory.chat import BufferedChatModel, ModelCapabilities, ModelProfile
from agent_memory.chat_claims import ChatClaimGenerator
from agent_memory.domain import MemoryEvent, MemoryScope
from agent_memory.extraction_result import ExtractionFormatError, ExtractionProviderError
from agent_memory.kernel import MemoryKernel
from agent_memory.providers import ReciprocalRankFusionReranker, TrustedMemoryPolicy
from agent_memory.retrieval.model_contracts import ModelError

SCOPE = MemoryScope("tenant", session_id="s")
CLAIM = dict(key="drink", value="tea", text="I prefer tea.", modality="asserted", confidence=.95)
EVENT = MemoryEvent(SCOPE, "user.message", CLAIM["text"], occurred_at=at(1), ingested_at=at(1))
GATEWAY = ModelProfile("openai-compatible", "https://host.invalid/v1/", "alias",
                       ModelCapabilities(True), 4096, 128, "test-vocab", "test-template")
LOCAL = replace(GATEWAY, provider="ollama", base_url="http://localhost:11434", model="qwen:local")


class Wire:
    def __init__(self):
        self.requests = []
        self.receipts = []
        self.output = json.dumps({"claims": [CLAIM]})
        self.overrides = {}

    async def send(self, url, body, **limits):
        self.requests.append((url, body, limits))
        if isinstance(self.output, BaseException):
            raise self.output
        if isinstance(self.output, bytes):
            return self.output
        message = dict(role="assistant", content=self.output)
        if url.endswith("/api/chat"):
            obj = dict(model=LOCAL.model, done=True, done_reason="stop", message=message,
                       prompt_eval_count=50, eval_count=20)
        else:
            obj = dict(model="observed-v3", choices=[dict(message=message, finish_reason="stop")],
                       usage=dict(prompt_tokens=50, completion_tokens=20))
        return json.dumps({**obj, **self.overrides}).encode()

    def generator(self, cfg=GATEWAY, **kwargs):
        options = dict(count_payload=lambda _: 50, approve_counter=lambda profile, fn: True)
        model = BufferedChatModel(cfg, self.send, self.receipts.append, **(options | kwargs))
        return ChatClaimGenerator(model, ("drink",))


@pytest.mark.parametrize("profile", [GATEWAY, LOCAL])
def test_native_claims_use_full_packet_and_host_write_policy(store, profile):
    async def run():
        wire, counted = Wire(), []

        def counter(packet):
            counted.append(packet.encode())
            return 50

        async with store() as (engine, _, scope, _):
            generator = wire.generator(profile, count_payload=counter)
            kernel = MemoryKernel(engine.repository, generator.extractor(), TrustedMemoryPolicy(),
                                  ReciprocalRankFusionReranker())
            event = replace(EVENT, scope=scope, idempotency_key="one", metadata={"private": "secret"})
            result = await kernel.ingest_event(event)
            assert result.extraction.accepted_count == 1
            assert (await kernel.ingest_event(event)).duplicate
            claim, = await kernel.get_state(scope)
            assert (claim.value, claim.provenance.model) == ("tea", profile.model)
            assert claim.provenance.provider == profile.provider
            assert claim.provenance.source_event_ids == (event.id,)
            assert claim.scope == scope
            (url, raw, limits), = wire.requests
            assert counted == [raw] and b"secret" not in raw
            assert limits == {"max_response_bytes": 32768, "timeout_seconds": 30}
            request = json.loads(raw)
            assert request["stream"] is False and request["messages"][1]["content"] == EVENT.content
            receipt, = wire.receipts
            assert (receipt.token_count_mode, receipt.output_mode) == ("exact", "native_schema")
            assert receipt.error is None and receipt.observed_at.tzinfo
            assert (receipt.reported_input, receipt.reported_output) == (50, 20)
            assert receipt.actual_microunits is None and receipt.retries == 0
            assert receipt.latency_ns >= 0
            if profile == LOCAL:
                assert url == "http://localhost:11434/api/chat"
                assert not request["shift"] and not request["truncate"]
                assert request["options"]["num_ctx"] == 4096
                assert request["options"]["num_predict"] == 128
                schema = request["format"]
                assert receipt.observed_model == LOCAL.model
            else:
                assert url == "https://host.invalid/v1/chat/completions"
                assert request["max_completion_tokens"] == 128 and "options" not in request
                schema = request["response_format"]["json_schema"]["schema"]
                assert receipt.observed_model == "observed-v3"
            assert not schema["additionalProperties"]
            for content, row, reason in (
                ("I like water.", CLAIM, "source_quote_unavailable"),
                (EVENT.content, dict(CLAIM, modality="planned"), "non_asserted_modality"),
            ):
                wire.output = json.dumps({"claims": [row]})
                res = await kernel.ingest_event(MemoryEvent(scope, "user.message", content))
                assert not res.claim_ids and res.extraction.rejections[0].reason == reason
            assert await kernel.get_state(scope) == (claim,)

    asyncio.run(run())


@pytest.mark.parametrize("profile", [GATEWAY, LOCAL])
def test_text_mode_and_estimates_are_explicit(profile):
    wire = Wire()
    generator = wire.generator(replace(profile, capabilities=ModelCapabilities(False, True)),
                               count_payload=None, approve_counter=None, allow_estimate=True)
    assert len(asyncio.run(generator.extractor().extract(EVENT))) == 1
    request = json.loads(wire.requests[0][1])
    assert "response_format" not in request and "format" not in request
    assert "additionalProperties" in request["messages"][0]["content"]
    receipt, = wire.receipts
    assert receipt.token_count_mode == "estimated" and receipt.counted_input > 0
    assert receipt.output_mode == "validated_text"
    wire.output = json.dumps({"claims": [dict(CLAIM, scope="tenant")]})
    with pytest.raises(ExtractionFormatError):
        asyncio.run(generator.extractor().extract(EVENT))
    assert wire.receipts[-1].error == "invalid_structured_output"


@pytest.mark.parametrize("endpoint", [
    "http://host.invalid/v1", "https://host.invalid", "https://host.invalid/v1?key=secret",
    "https://user@host.invalid/v1", "https://host.invalid/v1#fragment",
])
def test_no_ambient_or_credential_bearing_endpoint(endpoint):
    with pytest.raises(ValueError):
        replace(GATEWAY, base_url=endpoint)


def test_no_implicit_downgrade_or_unapproved_counter():
    with pytest.raises(ModelError):
        ModelCapabilities(False)
    with pytest.raises(ModelError):
        Wire().generator(count_payload=None, approve_counter=None)
    with pytest.raises(ModelError):
        Wire().generator(approve_counter=None)
    with pytest.raises(ValueError):
        ChatClaimGenerator(Wire().generator().chat, ("atom:reserved",))


@pytest.mark.parametrize("tokens", [True, 0, 3969, 1.5])
def test_no_dispatch_when_count_invalid_or_over_reservation(tokens):
    wire = Wire()
    with pytest.raises(ExtractionProviderError):
        asyncio.run(wire.generator(count_payload=lambda _: tokens).extractor().extract(EVENT))
    assert not wire.requests and not wire.receipts[0].dispatched


def test_counter_approval_rechecked_and_exact_window_accepted():
    wire = Wire()
    approvals = iter((True, False))
    with pytest.raises(ExtractionProviderError):
        asyncio.run(wire.generator(approve_counter=lambda *_: next(approvals)).extractor().extract(EVENT))
    assert not wire.requests
    assert wire.receipts[0].error == "model_token_binding_unapproved"
    assert asyncio.run(wire.generator(replace(GATEWAY, context_tokens=178)).extractor().extract(EVENT))


@pytest.mark.parametrize("body", [
    '{"claims":[],"claims":[]}', '{"claims":[{}]}', '{"claims":[]} extra',
    json.dumps({"claims": [CLAIM, dict(CLAIM, value=42)]}),
    json.dumps({"claims": [dict(CLAIM, confidence=float("nan"))]}),
    json.dumps({"claims": [dict(CLAIM, key="other")]}),
    json.dumps({"claims": [CLAIM] * 9}),
])
def test_schema_validation_even_in_native_mode(body):
    wire = Wire()
    wire.output = body
    with pytest.raises(ExtractionFormatError):
        asyncio.run(wire.generator().extractor().extract(EVENT))
    assert len(wire.requests) == 1 and wire.receipts[0].error == "invalid_structured_output"


@pytest.mark.parametrize("profile", [GATEWAY, replace(LOCAL, capabilities=ModelCapabilities(False, True))])
def test_native_quality_rejections_preserve_event_and_independent_slot(store, profile):
    async def run():
        wire = Wire()
        generator = ChatClaimGenerator(wire.generator(profile).chat, ("drink", "city", "meal"))
        wire.output = json.dumps({"claims": [
            dict(CLAIM, value="coffee"),
            dict(CLAIM, key="city", value="Paris", text="I live in Paris."),
            dict(CLAIM, key="meal", value="rice", text="I eat rice."),
            dict(CLAIM, key="meal", value="soup", text="I eat soup."),
        ]})
        async with store() as (engine, _, scope, _):
            kernel = MemoryKernel(engine.repository, generator.extractor(), TrustedMemoryPolicy(),
                                  ReciprocalRankFusionReranker())
            event = replace(EVENT, scope=scope, idempotency_key="mixed",
                            content="I prefer tea. I live in Paris. I eat rice. I eat soup.")
            saved = await kernel.ingest_event(event)
            assert saved.extraction.accepted_count == 1
            assert [(r.index, r.reason) for r in saved.extraction.rejections] == [
                (0, "source_value_unverified"), (2, "ambiguous_claim_key"), (3, "ambiguous_claim_key"),
            ]
            assert [(c.key, c.value) for c in await kernel.get_state(scope)] == [("city", "Paris")]
            retry = await kernel.ingest_event(event)
            assert retry.duplicate and retry.event_id == saved.event_id
            assert len(wire.requests) == 1 and wire.receipts[0].error is None

    asyncio.run(run())


@pytest.mark.parametrize("cfg,overrides,output,reason", [
    (GATEWAY, {"usage": {"prompt_tokens": 51}}, None, "model_token_receipt_mismatch"),
    (LOCAL, {"eval_count": 129}, None, "model_token_receipt_mismatch"),
    (LOCAL, {"done_reason": "length"}, None, "invalid_model_response"),
    (LOCAL, {"model": "wrong"}, None, "invalid_model_response"),
    (GATEWAY, {"choices": []}, None, "invalid_model_response"),
    (LOCAL, {"message": dict(role="assistant", content="{}", tool_calls=[{}])},
     None, "invalid_model_response"),
    (GATEWAY, {"choices": [dict(finish_reason="stop", message=dict(
        role="assistant", refusal="secret", content="{}"))]}, None, "invalid_model_response"),
    (GATEWAY, {}, TimeoutError("secret"), "model_timeout"),
    (GATEWAY, {}, RuntimeError("secret"), "model_transport_failed"),
    (GATEWAY, {}, b"secret" * 16384, "model_response_budget_exceeded"),
    (replace(LOCAL, max_input_bytes=10), {}, None, "model_input_budget_exceeded"),
])
def test_failure_receipt_is_body_free_and_has_no_silent_retry(cfg, overrides, output, reason):
    wire = Wire()
    wire.overrides = overrides
    if output is not None:
        wire.output = output
    report = asyncio.run(wire.generator(cfg).extractor(fail_open=True).extract_with_report(EVENT))
    assert not report.drafts and report.diagnostic.status == "error"
    assert report.diagnostic.rejections[0].reason == reason
    receipt, = wire.receipts
    assert receipt.error == reason and len(wire.requests) == int(receipt.dispatched)
    assert "secret" not in repr(receipt) + repr(report)


def test_cancellation_propagates():
    wire = Wire()
    wire.output = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(wire.generator().extractor().extract(EVENT))
    assert wire.receipts[0].error == "model_cancelled"


def test_deadline_cancels_cooperative_transport_without_retries():
    async def run():
        cancelled, receipts = asyncio.Event(), []

        async def send(*args, **kwargs):
            try:
                await asyncio.sleep(10)
            finally:
                cancelled.set()

        model = BufferedChatModel(replace(GATEWAY, timeout_seconds=1), send, receipts.append,
                                  allow_estimate=True)
        with pytest.raises(ExtractionProviderError):
            await ChatClaimGenerator(model, ("drink",)).generate_claims(EVENT)
        assert cancelled.is_set()
        receipt, = receipts
        assert receipt.dispatched and receipt.error == "model_timeout"

    asyncio.run(run())


@pytest.mark.parametrize("external", [False, True])
def test_transport_cannot_turn_cancellation_into_success(external):
    async def run():
        wire, entered, swallowed = Wire(), asyncio.Event(), asyncio.Event()

        async def send(*args, **kwargs):
            entered.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                asyncio.current_task().uncancel()
                swallowed.set()
                return await wire.send(*args, **kwargs)

        model = BufferedChatModel(replace(GATEWAY, timeout_seconds=1), send, wire.receipts.append,
                                  allow_estimate=True)
        task = asyncio.create_task(ChatClaimGenerator(model, ("drink",)).generate_claims(EVENT))
        await entered.wait()
        if external:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if external else ExtractionProviderError):
            await task
        assert swallowed.is_set()
        receipt, = wire.receipts
        assert receipt.error == ("model_cancelled" if external else "model_timeout")

    asyncio.run(run())


@pytest.mark.parametrize("raw", ["0.79999999999999999", "1.00000000000000001", "1e-400"])
def test_chat_must_not_round_confidence_before_admission(raw):
    wire = Wire()
    wire.output = wire.output.replace("0.95", raw)
    with pytest.raises(ExtractionFormatError):
        asyncio.run(wire.generator().extractor().extract(EVENT))
    assert wire.receipts[0].error == "invalid_structured_output"


def test_observe_routes_explicit_user_messages_and_preserves_retry_identity(store):
    from agent_memory import AgentMemory

    async def run():
        wire = Wire()
        async with store() as (engine, _, scope, clock):
            kernel = MemoryKernel(engine.repository, wire.generator().extractor(),
                                  TrustedMemoryPolicy(), ReciprocalRankFusionReranker())
            memory = await AgentMemory(kernel, scope).initialize()
            plain = await memory.observe(EVENT.content, idempotency_key="plain")
            assert not plain.claim_ids and not wire.requests
            for event_type in ("", " ", 1):
                with pytest.raises(ValueError, match="event_type"):
                    await memory.observe(EVENT.content, event_type=event_type)
            result = await memory.observe(EVENT.content, event_type="user.message",
                                          actor="user", idempotency_key="chat")
            assert result.extraction.accepted_count == 1
            # MemoryEvent captures its wall-clock default factories at class
            # definition. The store fixture freezes the kernel's read clock.
            # Keep the historical visibility check, then advance the test clock
            # to the actual persisted source rather than weakening that check.
            async with engine.repository.unit_of_work() as uow:
                source = await uow.get_source_event(scope, result.event_id)
            assert source is not None
            visible_at = max(source.occurred_at, source.ingested_at)
            if clock[0] < visible_at:
                assert not await memory.state()
            clock[0] = max(clock[0], visible_at)
            claim, = await memory.state()
            assert claim.value == "tea"
            assert claim.provenance.source_event_ids == (result.event_id,)
            duplicate = await memory.remember(EVENT.content, event_type="user.message",
                                              actor="user", idempotency_key="chat")
            assert duplicate.duplicate and duplicate.event_id == result.event_id
            with pytest.raises(ValueError, match="event idempotency conflict"):
                await memory.observe(EVENT.content, actor="user", idempotency_key="chat")
            assert len(wire.requests) == 1
            await memory.forget(memory_ids=(result.event_id,), erase=True)
            assert not await memory.state()
            with pytest.raises(ValueError, match="forgotten|deleted source identity"):
                await memory.observe(EVENT.content, event_type="user.message",
                                     actor="user", idempotency_key="chat")
            assert len(wire.requests) == 1

    asyncio.run(run())
