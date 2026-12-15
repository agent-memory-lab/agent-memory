"""Governed open extraction with a synthetic transport and real storage."""

import asyncio
import json
from datetime import timedelta
from unittest.mock import Mock

import pytest
import test_atom_admission as base
from test_durable_purge import client_for, envelope, source_id
from test_model_extraction import ModelPort

from agent_memory import AgentMemory, PredicateSpec, SourceAuthority
from agent_memory.consolidation.extraction_modes import ExtractionPolicy
from agent_memory.consolidation.model_extraction import (
    GENERATOR_PROMPT,
    OPEN_GENERATOR_PROMPT,
    OPEN_GENERATOR_SCHEMA,
    GovernedSourceCalls,
    ModelAtomGenerator,
    OpenVocabularyGenerator,
    _open_response,
)
from agent_memory.derived import HostGrantAuthority, ObservationService, ProcessingGrant
from agent_memory.domain import AtomReview
from agent_memory.operations.model_budget import BudgetAccount, ModelBudget
from agent_memory.retrieval.model_contracts import ModelError, ModelResponse, canonical

store = base.store
HOST = SourceAuthority("login", subjects=("alice",), predicates=("ink", "paper"))
SOURCE = "🖋用蓝色墨水，白纸或白纸。"


def atom(name, quote, **extra):
    return dict(subject_id="alice", predicate=name, source_quote=quote, value=quote,
                kind="preference", modality="asserted", **extra)


class Review:
    version = "test/1"

    async def review_atoms(self, event, candidates):
        return tuple(
            AtomReview(i, "supported", "durable", ("test",)) for i in range(len(candidates))
        )


async def configured(engine, kernel, scope, clock, mode, atoms, *, routed=False):
    _, session, client = await client_for(engine, kernel, scope, clock)
    await client.durable_append({**envelope(scope, "test", clock), "content": SOURCE}, session, 1)
    async with engine.repository.unit_of_work() as uow:
        event = await uow.get_source_event(scope, source_id(scope, "test"))
    policy = ExtractionPolicy([PredicateSpec("ink")], mode=mode)
    service = ObservationService(
        engine.repository, scope, base.POLICY, clock=lambda: clock[0],
        authority_id="local", authority_min_version=0,
    )
    await service.set_authority(
        HostGrantAuthority("local", ("alice",), clock[0] + timedelta(days=1))
    )
    await service.grant(ProcessingGrant(event.id, ("alice",)))
    ledger = ModelBudget(engine.repository)
    accounts = await ledger.configure((BudgetAccount("extraction", "run", "USD", "1", None),))
    port = ModelPort(OPEN_GENERATOR_PROMPT, OPEN_GENERATOR_SCHEMA)

    async def generate(request):
        port.calls.append(request)
        text = canonical({"atoms": atoms})
        return ModelResponse(f"```json\n{text}\n```", 40, 20, 100)

    async def guard(uow, coordinates):
        return coordinates.principal == "alice" and coordinates.purpose == "agent_context"

    port.generate = generate
    calls = GovernedSourceCalls(
        service, port, public_template=OPEN_GENERATOR_PROMPT, account_keys=accounts,
        principal="alice", project="research", purpose="agent_context", host_guard=guard,
    )
    generator = OpenVocabularyGenerator(calls, subjects=("alice",), primary_subject_id="alice")
    if routed:
        from agent_memory.model_execution import ModelRuntime
        from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest

        if mode != "schema-free":
            generator = generator.with_schema((PredicateSpec("ink"),), strict=mode == "strict")
        binding = ModelBinding(
            adapter_id=generator.version, endpoint="local", task="extractor", adapter=generator,
            context_tokens=4096, max_output_tokens=1024, structured=True,
        )

        async def authorize(selected, request, args):
            return selected is binding and args[0].id == event.id

        runtime = ModelRuntime(
            ModelRouter((binding,)), authorize=authorize, count_input=lambda b, a: 256,
        )
        generator = runtime.bind(RouteRequest(
            task="extractor", endpoint="local", authorized_ids={binding.adapter_id},
            input_tokens=3072, output_tokens=1024, structured=True, extract_method="generate_atoms",
        ))
        with pytest.raises(ValueError, match="requested schema"):
            ExtractionPolicy([PredicateSpec("other")], mode="strict").pipeline(generator, Review())
    pipeline = policy.pipeline(generator, Review())
    return event, policy, pipeline, calls.authority({}, clock[0]), port, ledger


async def grant(authority, event, clock, *, revoke=False):
    await authority.allow_processing(
        event.id, readers=("alice",), purposes=("agent_context",),
        expires_at=clock[0] + timedelta(hours=1), expected_version=int(revoke), revoked=revoke,
    )


@pytest.mark.parametrize("mode", ["schema-free", "guided", "strict"])
@pytest.mark.parametrize("routed", [False, True])
def test_retained_source_governed_open_proposals(store, mode, routed):
    async def run():
        async with store() as args:
            engine, _, scope, clock = args
            event, policy, pipeline, auth, port, ledger = await configured(
                *args, mode, [atom("ink", "蓝色"), atom("paper", "白纸或白纸"), atom("ink", "白纸")],
                routed=routed,
            )
            await grant(auth, event, clock)
            prepared = await pipeline.prepare(event, authority=HOST, policy=policy)
            assert prepared["audit"]["processing_state"] == "completed"
            assert len(port.calls) == len(await ledger.snapshot()) == 1
            payload = json.loads(port.calls[0].payload_json)
            request = json.loads(payload["messages"][-1]["content"])
            assert request["mode"] == mode
            if mode == "schema-free":
                assert "predicates" not in request
            else:
                assert request["predicates"] == {"ink": "string"}
                with pytest.raises(ValueError, match="unbound"):
                    ExtractionPolicy(mode="schema-free").pipeline(pipeline.generator, Review())
            assert "source_start" not in canonical(payload["format"])
            accepted, _, ambiguous = prepared["audit"]["reports"]
            assert (accepted["source_start"], accepted["source_end"]) == (2, 4)
            assert ambiguous["source_start"] is None
            receipt = await pipeline.publish_prepared(
                engine.repository, event, prepared, authority=HOST, policy=policy, retained=True,
            )
            rows = receipt.decisions
            assert {r.action for r in rows if "predicate_not_registered" in r.reasons} == {
                "REJECT" if mode == "strict" else "PENDING_VERIFICATION"
            }
            assert any("source_span_missing_ambiguous_or_mismatched" in r.reasons for r in rows)
            claims, _ = await base.state(engine, scope)
            assert [c.value for c in claims] == ["蓝色"]
            assert claims[0].provenance.source_event_ids == (event.id,)
            assert receipt.event_id == event.id

    asyncio.run(run())


def test_missing_grant_and_revoked_grant_prevent_dispatch_and_publication(store):
    async def run():
        async with store() as args:
            engine, _, scope, clock = args
            event, policy, pipeline, auth, port, ledger = await configured(
                *args, "guided", [atom("ink", "蓝色")]
            )
            with pytest.raises(ModelError, match="unauthorized"):
                await pipeline.prepare(event, authority=HOST, policy=policy)
            memory = await AgentMemory(args[1], scope).initialize()
            with pytest.raises(ModelError, match="unauthorized"):
                await memory.observe(SOURCE, actor="alice", pipeline=pipeline,
                                     authority=HOST, policy=policy)
            assert not port.calls and not await ledger.snapshot()
            await grant(auth, event, clock)
            prepared = await pipeline.prepare(event, authority=HOST, policy=policy)
            await grant(auth, event, clock, revoke=True)
            with pytest.raises(ModelError, match="unauthorized"):
                await pipeline.publish_prepared(
                    engine.repository, event, prepared, authority=HOST,
                    policy=policy, retained=True,
                )
            assert not (await base.state(engine, scope))[0]

    asyncio.run(run())


def test_forbidden_offset_cannot_select_one_of_two_identical_quotes(store):
    async def run():
        async with store() as args:
            event, policy, pipeline, auth, port, ledger = await configured(
                *args, "schema-free", [atom("ink", "白纸", source_start=7, source_end=9)]
            )
            await grant(auth, event, args[3])
            prepared = await pipeline.prepare(event, authority=HOST, policy=policy)
            assert not prepared["drafts"]
            assert prepared["audit"]["failure_codes"] == ["generation_failed"]
            assert prepared["audit"]["review_calls"] == 0
            assert len(port.calls) == len(await ledger.snapshot()) == 1

    asyncio.run(run())


@pytest.mark.parametrize("text", [
    '[]', '{"atoms":[]} {"atoms":[]}', '{"atoms":[],"atoms":[]}', '{"atoms":[{"a":1,"a":2}]}',
    '{"atoms":[1e999]}', '{"atoms":[NaN]}', 'prefix {"atoms":[]}', '```json\n{"atoms":[]}',
    '<think>secret</think>{"atoms":[]}', '{"atoms":"\\ud800"}',
])
def test_uncertain_or_malformed_envelopes_fail_closed(text):
    with pytest.raises(ValueError):
        _open_response(text)


def test_schema_free_rejects_fixed_predicates_even_through_model_router():
    from test_v8_model_execution import binding, request, runtime

    calls = Mock(spec=GovernedSourceCalls, template=GENERATOR_PROMPT, version="test/1")
    fixed = ModelAtomGenerator(calls, subjects=("alice",), predicates=("ink",))
    routed = runtime(binding("extractor", fixed)).bind(
        request("extractor", extract_method="generate_atoms")
    )
    for generator in (fixed, routed):
        with pytest.raises(ValueError, match="unbound"):
            ExtractionPolicy(mode="schema-free").pipeline(generator, Review())
