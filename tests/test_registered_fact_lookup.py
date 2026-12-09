"""Registered reads must agree with ordinary native delivery on the target fact."""

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest
import test_atom_admission as admission_tests
from test_atom_admission import POLICY, SELF, at, atom, source
from test_bounded_state_reads import legacy

from agent_memory.consolidation.admission import candidate_id
from agent_memory.domain import ForgetMode, ForgetRequest, MemoryQuery, ScopeLevel
from agent_memory.kernel import MemoryKernel
from agent_memory.providers import (
    MetadataClaimExtractor,
    ReciprocalRankFusionReranker,
    TrustedMemoryPolicy,
)
from agent_memory.retrieval.fact_lookup import FactAnswer, FactGroup
from agent_memory.runtime import AgentMemory

store = admission_tests.store

OWNER = "和平项目目前由谁负责？"
CITY = "当前城市？"


def configured(repo, routes, **options):
    return MemoryKernel(
        repo,
        MetadataClaimExtractor(),
        TrustedMemoryPolicy(),
        ReciprocalRankFusionReranker(),
        fact_questions=routes,
        **options,
    )


def receipt(bundle):
    assert bundle.retrieval_metadata["delivery_guard"]["status"] == "validated"
    return bundle.retrieval_metadata["fact_lookup"]


def test_claim_value_must_bind_to_the_visible_source_field(store):
    async def run():
        async with store() as (engine, _, scope, clock):
            cases = [
                ("负责人是李珂。", "负责人是李珂。", "周遥", None, None),
                ("负责人是李珂。", "负责人是李珂。", "周遥", "负责人是{value}。", None),
                ("周遥列席，负责人是李珂。", "周遥列席，负责人是李珂。", "周遥", None, None),
                ("旧消息写着负责人是李珂。", "负责人是李珂。", "李珂", "负责人是{value}。", None),
                (
                    "负责人是李珂。",
                    "负责人是李珂。",
                    "李珂",
                    "负责人是{value}。",
                    "source_template",
                ),
                ("李珂", "李珂", "李珂", None, "literal_value"),
                ('{"owner":false}', '{"owner":false}', False, None, "json_field"),
                ('{"owner":false}', '{"owner":false}', 0, None, None),
                ('{"owner":"A","owner":"B"}', '{"owner":"A","owner":"B"}', "B", None, None),
            ]
            for day, (raw, quote, value, template, binding) in enumerate(cases, 1):
                clock[0] = at(day)
                group = FactGroup(ScopeLevel.SESSION, claim_key="owner", value_template=template)
                case_scope = replace(scope, session_id=f"binding-{day}")
                memory = AgentMemory(configured(engine.repository, {OWNER: group}), case_scope)
                await memory.initialize()
                await memory.provider.ingest_event(
                    replace(
                        source(case_scope, raw, day=day),
                        metadata={"claims": [{"key": "owner", "text": quote, "value": value}]},
                    )
                )
                answer = await memory.recall_fact(OWNER)
                bundle = await memory.recall(OWNER)
                proof = receipt(bundle)["source_quote"]
                assert raw[proof["start"] : proof["end"]] == quote
                assert proof["value_binding"] == binding
                if binding:
                    assert (
                        answer.status == "supported" and answer.value == value and answer.citations
                    )
                    legacy_quote = {k: v for k, v in proof.items() if k != "value_binding"}
                    legacy_metadata = {
                        **bundle.retrieval_metadata,
                        "fact_lookup": {**receipt(bundle), "source_quote": legacy_quote},
                    }
                    assert (
                        FactAnswer.from_bundle(
                            replace(bundle, retrieval_metadata=legacy_metadata)
                        ).status
                        == "partial"
                    )
                else:
                    assert answer == FactAnswer("partial", None, (), "source_value_unverified")

    asyncio.run(run())


@pytest.mark.parametrize("registered", [False, True])
def test_retrieval_request_retries_revalidate_and_preserve_trace_links(store, registered):
    async def run():
        async with store() as (engine, writer, scope, clock):
            group = FactGroup(ScopeLevel.SESSION, claim_key="owner")
            lookup = configured(engine.repository, {"owner": group} if registered else {})
            first = await writer.ingest_event(
                replace(
                    source(scope, "A"),
                    metadata={"claims": [{"key": "owner", "text": "A", "value": "A"}]},
                )
            )
            query = MemoryQuery(scope, "owner", request_id="fixed-retry")
            a, b = await asyncio.gather(lookup.retrieve(query), lookup.retrieve(query))
            assert a.bundle_id == b.bundle_id and a.citations == b.citations
            with pytest.raises(ValueError, match="request_id already bound"):
                await lookup.retrieve(replace(query, text="different"))
            clock[0] = at(2)
            await writer.ingest_event(
                replace(
                    source(scope, "B", day=2),
                    metadata={"claims": [{"key": "owner", "text": "B", "value": "B"}]},
                )
            )
            c, d = await asyncio.gather(lookup.retrieve(query), lookup.retrieve(query))
            assert c.bundle_id == d.bundle_id != a.bundle_id
            assert [entry.value for entry in c.current_state] == ["B"]
            async with engine.repository.unit_of_work() as uow:
                for bundle in (a, c):
                    trace = await uow.find_feedback_record(bundle.bundle_id, "retrieval")
                    assert bundle.current_state[0].id in trace["payload"]["returned_memory_ids"]
            await writer.forget(
                ForgetRequest(scope, memory_ids=(first.event_id,), mode=ForgetMode.ERASE)
            )
            retried = await lookup.retrieve(query)
            assert [entry.value for entry in retried.current_state] == ["B"]
            assert all(first.event_id not in cite.source_event_ids for cite in retried.citations)
            assert (await lookup.retrieve(query)).bundle_id == retried.bundle_id
            with pytest.raises(ValueError, match="request_id already bound"):
                await lookup.retrieve(replace(query, token_budget=256))
            for _ in range(2):
                await writer.forget(ForgetRequest(scope, all_in_scope=True, mode=ForgetMode.ERASE))
                empty = await lookup.retrieve(query)
                assert not empty.citations and not empty.current_state
                assert (await lookup.retrieve(query)).bundle_id == empty.bundle_id

    asyncio.run(run())


def test_claim_point_shadow_and_governed_ancestry(store):
    async def run():
        async with store() as (engine, original, scope, clock):
            group = FactGroup(ScopeLevel.SESSION, claim_key="owner-063")
            kernel = configured(engine.repository, {OWNER: group})
            observation = await legacy(original, scope, prefix="owner")
            clock[0] = at(2)
            q = MemoryQuery(scope, OWNER, limit=1)
            broad = await original.retrieve(
                replace(q, request_id=uuid4().hex, limit=100, token_budget=16000)
            )
            expected = [c for c in broad.current_state if c.key == group.claim_key]
            assert len(expected) == 1
            result = await kernel.retrieve(q)
            assert list(result.current_state) == expected
            assert result.citations == tuple(
                c for c in broad.citations if c.memory_id == expected[0].id
            )
            assert receipt(result)["initial_records"] == receipt(result)["final_records"] == 1
            assert receipt(result)["reason"] == "source_quote_unavailable"
            foreign = await kernel.retrieve(
                replace(q, request_id=uuid4().hex, scope=replace(scope, session_id="other"))
            )
            assert receipt(foreign)["status"] == "unknown" and not foreign.citations
            await original.ingest_event(source(scope, identity="different-event"))
            async with engine.repository.unit_of_work() as uow:
                await uow.save_admission_record(
                    scope,
                    "governed-source",
                    "different-event",
                    "another-slot",
                    {"action": "L0_ONLY", "source_event_ids": [observation.event_id]},
                    0,
                )
            hidden = await kernel.retrieve(replace(q, request_id=uuid4().hex, trace_enabled=False))
            assert receipt(hidden)["status"] == "unknown" and not hidden.citations

    asyncio.run(run())


def test_atom_point_shadow_conflict_erase_history(store):
    async def run():
        async with store() as (engine, original, scope, clock):
            group = FactGroup(ScopeLevel.SESSION, "alice", "city")
            kernel = configured(engine.repository, {CITY: group})
            event = source(scope)
            proposal = atom()
            await engine.admit(event, [proposal], authority=SELF, policy=POLICY)
            q = MemoryQuery(scope, CITY, limit=1)
            clock[0] = at(2)
            first = await kernel.retrieve(q)
            shadow = await original.retrieve(replace(q, request_id=uuid4().hex, token_budget=2048))
            assert first.current_state == shadow.current_state
            assert (
                first.citations
                == tuple(c for c in shadow.citations if c.memory_id == first.current_state[0].id)[
                    :1
                ]
            )
            support = first.retrieval_metadata["atom_support"][first.current_state[0].id]
            assert support["evidence"][0]["source_quote"] == event.content
            conflict = atom("Shanghai", valid_from=at(1))
            later = next(
                e
                for i in range(10000)
                if candidate_id(
                    (e := source(scope, conflict.text, day=2, identity=f"late-{i}")), conflict
                )
                > candidate_id(event, proposal)
            )
            receipt2 = await engine.admit(later, [conflict], authority=SELF, policy=POLICY)
            assert receipt2.decisions[0].action == "CONTESTED"
            clock[0] = at(3)
            blocked = await kernel.retrieve(replace(q, request_id=uuid4().hex))
            assert receipt(blocked)["status"] == "conflict" and not blocked.citations
            assert receipt(blocked)["final_records"] == 2
            then = await kernel.retrieve(
                replace(q, request_id=uuid4().hex, valid_at=at(1), known_at=at(1))
            )
            assert then.current_state[0].value == "Hangzhou"
            await original.forget(
                ForgetRequest(scope, memory_ids=(event.id,), mode=ForgetMode.ERASE)
            )
            erased = await kernel.retrieve(
                replace(q, request_id=uuid4().hex, valid_at=at(1), known_at=at(1))
            )
            assert not erased.citations and receipt(erased)["status"] == "unknown"

    asyncio.run(run())


def test_fact_trace_revocation_is_rechecked(store, monkeypatch):
    async def run():
        async with store() as (engine, original, scope, clock):
            observation = await legacy(original, scope, count=1, prefix="owner")
            clock[0] = at(2)
            kernel = configured(
                engine.repository, {OWNER: FactGroup(ScopeLevel.SESSION, claim_key="owner-000")}
            )
            method = engine.repository.read_fact_group
            calls = 0

            async def read(*args, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 2:
                    await original.forget(
                        ForgetRequest(
                            scope, memory_ids=(observation.event_id,), mode=ForgetMode.ERASE
                        )
                    )
                return await method(*args, **kwargs)

            monkeypatch.setattr(engine.repository, "read_fact_group", read)
            result = await kernel.retrieve(MemoryQuery(scope, OWNER))
            assert calls == 2 and receipt(result)["status"] == "unknown" and not result.citations

    asyncio.run(run())


def test_facade_routes_only_registered_text(tmp_path):
    class Pipeline:
        async def retrieve(self, query, state):
            raise RuntimeError("ordinary pipeline called")

    async def run():
        async with AgentMemory.local(
            tmp_path / "point.db",
            recall_pipeline=Pipeline(),
            fact_questions={OWNER: FactGroup(ScopeLevel.SESSION, claim_key="lead")},
            require_delivery_guard=True,
        ) as memory:
            assert receipt(await memory.recall(OWNER))["status"] == "unknown"
            with pytest.raises(RuntimeError, match="ordinary pipeline called"):
                await memory.recall("开放问题")

    asyncio.run(run())


def test_full_group_cap_reports_partial_without_masking_independent_slots(store):
    async def run():
        async with store() as (engine, _, scope, clock):
            event = source(scope)
            await engine.admit(event, [atom()], authority=SELF, policy=POLICY)
            group = FactGroup(ScopeLevel.SESSION, "alice", "city")
            other = FactGroup(ScopeLevel.SESSION, "alice", "locale")
            row = (await engine.repository.admission_records(scope))[0]
            kernel = configured(engine.repository, {CITY: group, "语言？": other})
            # Same source, distinct unpublished candidates, with the conflict last in ID order.
            async with engine.repository.unit_of_work() as uow:
                for i in range(1022):
                    await uow.save_admission_record(
                        scope,
                        f"pending-{i:04d}",
                        event.id,
                        row["slot_key"],
                        {"action": "PENDING_VERIFICATION", "valid_from": at(1).isoformat()},
                        0,
                    )
                await uow.save_admission_record(
                    scope,
                    "zz-final-disagreement",
                    event.id,
                    row["slot_key"],
                    {"action": "CONTESTED", "valid_from": at(1).isoformat()},
                    0,
                )
            clock[0] = at(2)
            full = await kernel.retrieve(MemoryQuery(scope, CITY, limit=1))
            assert receipt(full)["final_records"] == 1024 and receipt(full)["status"] == "conflict"
            async with engine.repository.unit_of_work() as uow:
                await uow.save_admission_record(
                    scope,
                    "zz-overflow",
                    event.id,
                    row["slot_key"],
                    {"action": "PENDING_VERIFICATION", "valid_from": at(1).isoformat()},
                    0,
                )
            large = await kernel.retrieve(MemoryQuery(scope, CITY, limit=1))
            assert receipt(large)["reason"] == "group_capacity" and not large.citations
            separate = await kernel.retrieve(MemoryQuery(scope, "语言？"))
            assert (
                receipt(separate)["status"] == "unknown" and receipt(separate)["final_records"] == 0
            )

    asyncio.run(run())


def test_registered_project_change_and_withdrawal_through_sdk(store):
    from agent_memory_sdk import EmbeddedMemoryClient

    from agent_memory.consolidation.admission import AdmissionPolicy
    from agent_memory.consolidation.contributions import ContributionMemory
    from agent_memory.domain import AtomDraft, PredicateSpec, SourceAuthority
    from agent_memory.mcp import MCPRequestContext

    async def run():
        async with store() as (engine, original, scope, clock):
            group = FactGroup(ScopeLevel.SESSION, "project:peace", "owner")
            reader = configured(engine.repository, {OWNER: group})
            client = EmbeddedMemoryClient(reader, MCPRequestContext(scope))
            policy = AdmissionPolicy([PredicateSpec("owner")])
            authority = SourceAuthority(
                "project-register",
                kind="tool_observation",
                subjects=(group.subject_id,),
                predicates=(group.predicate,),
            )
            saved = []
            for name, day in (("李珂", 1), ("周遥", 5)):
                clock[0] = at(day)
                text = f"和平项目负责人是{name}。"
                event = source(scope, text, day=day)
                draft = AtomDraft(
                    group.subject_id, group.predicate, name, text, text, valid_from=at(day)
                )
                result = await engine.admit(event, [draft], authority=authority, policy=policy)
                saved.append((event, result.candidate_ids[0]))
            ending = source(scope, "李珂从五日起卸任和平项目负责人。", day=5)
            service = ContributionMemory(engine, scope, principal="register")
            await service.transition(
                saved[1][1],
                predecessor_ids=[saved[0][1]],
                valid_from=at(5),
                event=ending,
                expected_versions=await service.snapshot(saved[1][1]),
                authority=authority,
                policy=policy,
                source_quote=ending.content,
            )
            clock[0] = at(10)
            result = await client.retrieve(OWNER)
            assert [c["value"] for c in result["current_state"]] == ["周遥"]
            await original.forget(
                ForgetRequest(scope, memory_ids=(saved[1][0].id,), mode=ForgetMode.ERASE)
            )
            now = await client.retrieve(OWNER)
            assert (
                now["retrieval_metadata"]["fact_lookup"]["status"] == "unknown"
                and not now["citations"]
            )
            old = await client.retrieve(
                OWNER, valid_at=at(2).isoformat(), known_at=at(10).isoformat()
            )
            assert old["current_state"][0]["value"] == "李珂"
            assert old["citations"][0]["source_event_ids"] == [saved[0][0].id]
            row = await engine.repository.admission_record(scope, saved[0][1])
            assert row["payload"]["transitions"][0]["end_support"]["source_event_id"] == ending.id

    asyncio.run(run())


def test_sqlite_registered_reads_and_trace_do_not_drain_unrelated_lexical_backlog(tmp_path):
    from contextlib import closing

    async def run():
        async with AgentMemory.local(
            tmp_path / "point.db",
            fact_questions={OWNER: FactGroup(ScopeLevel.SESSION, claim_key="owner-000")},
        ) as memory:
            await legacy(memory.provider, memory.scope, count=1, prefix="owner")
            repo = memory.provider._repository
            with closing(repo._connect()) as conn, conn:
                conn.execute("INSERT INTO lexical_dirty VALUES ('events','unrelated-pending')")
            bundle = await memory.recall(OWNER)
            assert receipt(bundle)["reason"] == "source_quote_unavailable"
            with closing(repo._connect()) as conn:
                assert conn.execute(
                    "SELECT 1 FROM lexical_dirty WHERE source_id='unrelated-pending'"
                ).fetchone()
                assert conn.execute(
                    "SELECT 1 FROM evolution_records WHERE record_type='retrieval' "
                    "AND json_extract(payload_json, '$.bundle_id')=?",
                    (bundle.bundle_id,),
                ).fetchone()

    asyncio.run(run())


def test_nested_governance_source_and_transitive_event_dependency(store):
    async def run():
        async with store() as (engine, original, scope, clock):
            from agent_memory.domain import MemoryEvent

            upstream = source(scope, identity="upstream")
            verifier = source(scope, identity="verifier")
            await original.ingest_event(upstream)
            await original.ingest_event(verifier)
            await original.ingest_event(
                MemoryEvent(
                    scope,
                    "derived",
                    "first hop",
                    id="hop",
                    occurred_at=at(1),
                    metadata={"source_event_ids": [upstream.id]},
                )
            )
            await original.ingest_event(
                MemoryEvent(
                    scope,
                    "fact",
                    "和平项目负责人为唐怡",
                    id="end",
                    occurred_at=at(1),
                    metadata={
                        "source_event_ids": ["hop"],
                        "claims": [
                            {"key": "owner", "value": "唐怡", "text": "和平项目负责人为唐怡"}
                        ],
                    },
                )
            )
            clock[0] = at(2)
            lookup = configured(
                engine.repository,
                {
                    OWNER: FactGroup(
                        ScopeLevel.SESSION,
                        claim_key="owner",
                        value_template="和平项目负责人为{value}",
                    )
                },
            )
            assert (
                receipt(await lookup.retrieve(MemoryQuery(scope, OWNER)))["status"] == "supported"
            )
            async with engine.repository.unit_of_work() as uow:
                await uow.save_admission_record(
                    scope,
                    "check",
                    verifier.id,
                    "protected",
                    {"action": "L0_ONLY", "evidence": [{"source_event_id": upstream.id}]},
                    0,
                )
            assert receipt(await lookup.retrieve(MemoryQuery(scope, OWNER)))["status"] == "unknown"
            assert not any(c.key == "owner" for c in await original.get_state(scope))

    asyncio.run(run())


def test_full_reader_counter_can_charge_atom_quotes_after_authorization(store):
    from agent_memory.retrieval.lossless_packing import LosslessBudget

    async def run():
        async with store() as (engine, _, scope, clock):
            await engine.admit(source(scope), [atom()], authority=SELF, policy=POLICY)
            clock[0] = at(2)

            def final(bundle):
                assert bundle.retrieval_metadata["fact_lookup"]["status"] == "supported"
                assert bundle.retrieval_metadata["delivery_guard"]["status"] == "validated"
                assert bundle.retrieval_metadata["atom_support"]
                marked = bundle.retrieval_metadata.get("packing_final_delivery_recounted")
                return 129 if marked else 127

            reader = configured(
                engine.repository,
                {CITY: FactGroup(ScopeLevel.SESSION, "alice", "city")},
                lossless_packing_budget=LosslessBudget(lambda *_: 48, "bound-reader", final),
            )
            with pytest.raises(ValueError, match="final delivery payload exceeds"):
                await reader.retrieve(MemoryQuery(scope, CITY, token_budget=128))

    asyncio.run(run())
