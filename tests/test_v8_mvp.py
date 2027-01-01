"""One correction supplies both the cited historical fact and a restricted audit count."""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
import test_atom_admission as base
from test_atom_admission import at
from test_registered_fact_lookup import configured

from agent_memory import AgentMemory
from agent_memory.domain import Citation, MemoryQuery, MemoryScope, ScopeLevel
from agent_memory.providers import TrustedMemoryPolicy
from agent_memory.retrieval.census import CensusPolicy, CensusWindow
from agent_memory.retrieval.census_handoff import CensusRoute
from agent_memory.retrieval.evidence_research import EvidenceRequirement, QueryContract
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.fact_lookup import FactGroup
from agent_memory.retrieval.sqlite_census_delivery import SQLiteCensusDelivery
from agent_memory.retrieval.sqlite_census_handoff import SQLiteCensusHandoff
from agent_memory.runtime import MemoryLimits

store = base.store
QUESTION = "Which pool serves Orion?"
GROUP = FactGroup(ScopeLevel.SESSION, claim_key="orion.pool")


async def seed(repo, scope, clock):
    kernel = configured(repo, {QUESTION: GROUP}, require_delivery_guard=True)
    memory = await AgentMemory(kernel, scope).initialize()
    clock[0] = at(1)
    first = await memory.remember_fact(QUESTION, "A", valid_from=at(1), idempotency_key="r1")
    clock[0] = at(9)
    prior = await memory.remember_fact(QUESTION, "B", valid_from=at(9), idempotency_key="r2")
    clock[0] = at(15)
    return memory, first, prior


def correction(prior):
    return dict(
        valid_from=at(5), corrects_id=prior.claim_ids[0], idempotency_key="r3", actor="host",
    )


def test_fact_correction_keeps_the_original_knowledge_and_rejects_changed_replays(store):
    async def run():
        async with store() as (engine, _, scope, clock):
            memory, first, prior = await seed(engine.repository, scope, clock)
            args = correction(prior)
            saved = await memory.remember_fact(QUESTION, "B", **args)
            clock[0] = at(16)
            replay = await memory.remember_fact(QUESTION, "B", **args)
            assert replay.duplicate and replay.event_id == saved.event_id
            assert replay.claim_ids == saved.claim_ids
            changes = (("C", {}), ("B", {"actor": "other"}), ("B", {"valid_from": at(6)}))
            for value, change in changes:
                with pytest.raises(ValueError):
                    await memory.remember_fact(QUESTION, value, **(args | change))

            for valid, known, expected, receipt in (
                (7, 12, "A", first), (7, 15, "B", saved), (10, 12, "B", prior),
            ):
                answer = await memory.recall_fact(QUESTION, valid_at=at(valid), known_at=at(known))
                assert (answer.status, answer.value) == ("supported", expected)
                assert answer.citations == (Citation(receipt.claim_ids[0], (receipt.event_id,)),)

            other_scope = replace(scope, session_id="other")
            other = await AgentMemory(memory.provider, other_scope).initialize()
            assert (await other.recall_fact(QUESTION)).status == "unknown"
            await memory.forget(memory_ids=(saved.event_id,), erase=True)
            erased = await memory.recall_fact(QUESTION, valid_at=at(7), known_at=at(16))
            assert (erased.status, erased.value, erased.citations) == ("unknown", None, ())
            with pytest.raises(ValueError):
                await memory.remember_fact(QUESTION, "B", **args)
            old = await memory.recall_fact(QUESTION, valid_at=at(7), known_at=at(12))
            assert old.value == "A"

    asyncio.run(run())


async def audit(memory, repo):
    policy = CensusPolicy(
        "audit", GROUP.correction_event_type(memory.scope), window=CensusWindow(at(1), at(20)),
    )
    if hasattr(repo, "pool"):
        from agent_memory_postgres.census import PostgresCensusDelivery, PostgresCensusHandoff

        ledger = PostgresCensusDelivery(memory, policy)
        await ledger.register()
        return ledger, PostgresCensusHandoff(ledger)
    backend = SQLiteResearchBackend.from_memory(memory, census_policies=(policy,))
    await backend.enable_census_epochs(memory.scope)
    ledger = SQLiteCensusDelivery(backend)
    return ledger, SQLiteCensusHandoff(ledger)


def test_correction_is_counted_once_and_failed_write_preserves_the_previous_ticket(store):
    async def run():
        async with store() as (engine, _, scope, clock):
            memory, _, prior = await seed(engine.repository, scope, clock)
            ledger, link = await audit(memory, engine.repository)
            auth = dict(actor="Lin", purpose="review")
            route = CensusRoute("Lin", "Kai", "reviewer", "review", "audit")
            await ledger.set_access(**auth, domain="audit", allowed=True)
            await link.set_route(route, allowed=True)

            async def deliver(request, expected):
                query = MemoryQuery(scope, "corrections", request_id=request)
                req = EvidenceRequirement("rows", "changes", "enumeration", ("census",), "audit")
                contract = QueryContract(query, (req,), actor="Lin")
                ticket = await ledger.prepare(contract, **auth)
                assert await ledger.commit(ticket, contract, **auth) == "accepted"
                args = ticket, contract, route
                assert await link.stage(*args) == "staged"
                assert await link.accept(*args) == "accepted"
                assert (await link.read(*args)).count == expected
                return args

            # A visible parent can have the same field name and an unrelated history.
            tenant = scope.project(ScopeLevel.TENANT)
            parent_group = replace(GROUP, scope_level=ScopeLevel.TENANT)
            parent = await AgentMemory(
                configured(engine.repository, {QUESTION: parent_group}), tenant,
            ).initialize()
            initial = await parent.remember_fact(
                QUESTION, "X", valid_from=at(1), idempotency_key="r1",
            )
            await parent.remember_fact(QUESTION, "Y", **correction(initial))
            before = await deliver("before", 0)
            args = correction(prior)
            bad_target = args | {"corrects_id": prior.event_id}
            with pytest.raises(ValueError):
                await memory.remember_fact(QUESTION, "B", **bad_target)
            assert (await link.read(*before)).count == 0
            saved = await memory.remember_fact(QUESTION, "B", **args)
            assert not saved.duplicate
            assert await ledger.commit(*before[:2], **auth) == "stale_decision"
            after = await deliver("after", 1)
            assert (await memory.remember_fact(QUESTION, "B", **args)).duplicate
            assert (await link.read(*after)).count == 1
            await link.set_route(route, allowed=False)
            with pytest.raises(PermissionError):
                await link.read(*after)

    asyncio.run(run())


def test_archived_fact_cannot_be_replayed_or_used_as_a_correction_target(store):
    async def run():
        async with store() as (engine, _, scope, clock):
            memory, _, prior = await seed(engine.repository, scope, clock)
            await memory.forget(memory_ids=(prior.event_id,))
            with pytest.raises(ValueError):
                await memory.remember_fact(
                    QUESTION, "B", valid_from=at(9), idempotency_key="r2",
                )
            with pytest.raises(ValueError):
                await memory.remember_fact(QUESTION, "C", **correction(prior))

    asyncio.run(run())


@pytest.mark.parametrize("erase", [False, True])
def test_forgotten_claim_cannot_return_an_empty_or_stale_receipt(store, erase):
    async def run():
        async with store() as (engine, _, scope, clock):
            memory, _, prior = await seed(engine.repository, scope, clock)
            await memory.forget(memory_ids=prior.claim_ids, erase=erase)
            with pytest.raises(ValueError):
                await memory.remember_fact(
                    QUESTION, "B", valid_from=at(9), idempotency_key="r2",
                )

    asyncio.run(run())


def test_registered_writes_require_a_trusted_field_and_policy_on_every_attempt(tmp_path):
    class Policy(TrustedMemoryPolicy):
        allowed = True

        async def accept_claim(self, event, claim):
            return self.allowed

    async def run():
        policy = Policy()
        scope = MemoryScope("demo", session_id="one")
        questions = {QUESTION: GROUP, "parent": replace(GROUP, scope_level=ScopeLevel.TENANT)}
        args = dict(valid_from=at(1), idempotency_key="retry")
        async with AgentMemory.local(
            tmp_path / "policy.db", scope=scope, fact_questions=questions, policy=policy,
            limits=MemoryLimits(max_event_characters=5),
        ) as memory:
            for question, value in (("unknown", "A"), ("parent", "A"), (QUESTION, "toolong")):
                with pytest.raises(ValueError):
                    await memory.remember_fact(question, value, **args)
            with pytest.raises(ValueError, match="window"):
                CensusPolicy("audit", GROUP.correction_event_type(scope))
            with pytest.raises(ValueError):
                await memory.remember("A", event_type=GROUP.correction_event_type(scope))
            with pytest.raises(ValueError):
                await memory.remember_fact(
                    QUESTION, "A", valid_from=at(1).replace(tzinfo=None), idempotency_key="retry",
                )
            await memory.remember_fact(QUESTION, "A", **args)
            with pytest.raises(ValueError):
                await memory.remember("A", idempotency_key="retry")
            policy.allowed = False
            with pytest.raises(PermissionError):
                await memory.remember_fact(QUESTION, "A", **args)
            with pytest.raises(PermissionError):
                await memory.remember_fact(QUESTION, "B", valid_from=at(2), idempotency_key="new")
            assert (await memory.recall_fact(QUESTION, valid_at=at(3))).value == "A"
        async with AgentMemory.local(
            tmp_path / "policy.db", scope=scope, fact_questions=questions,
            limits=MemoryLimits(max_metadata_bytes=5),
        ) as memory:
            with pytest.raises(ValueError, match="max_metadata_bytes"):
                await memory.remember_fact(QUESTION, "A", **args)

    asyncio.run(run())


def test_runnable_example(tmp_path):
    from examples.v8_mvp import run

    assert asyncio.run(run(tmp_path / "orion.db")) == {
        "host": {"then": "A", "now": "B", "cited": True,
                 "duplicate": True, "after_erasure": "unknown"},
        "reviewer": {"corrections": 1, "after_revocation": "denied"},
    }


@pytest.mark.parametrize("erase", [False, True])
def test_reopen_and_later_publications_preserve_a_forgotten_interval(store, tmp_path, erase):
    async def run():
        async with store() as (engine, _, scope, clock):
            repo = engine.repository
            memory, first, prior = await seed(repo, scope, clock)
            saved = await memory.remember_fact(QUESTION, "B", **correction(prior))
            await memory.forget(memory_ids=(saved.event_id,), erase=erase)
            if hasattr(repo, "pool"):
                fresh = type(repo).from_dsn(repo.pool.conninfo, max_size=2)
            else:
                fresh = type(repo)(tmp_path / "admission.db")
            await memory.provider.close()
            kernel = configured(fresh, {QUESTION: GROUP}, require_delivery_guard=True)
            async with AgentMemory(kernel, scope) as reopened:
                async def check_gap(day):
                    a = await reopened.recall_fact(QUESTION, valid_at=at(day))
                    assert (a.status, a.value, a.citations) == ("unknown", None, ())

                clock[0] = at(16)
                await check_gap(7)
                later = await reopened.remember_fact(
                    QUESTION, "C", valid_from=at(16), idempotency_key="r4",
                )
                await check_gap(5)
                await check_gap(12)
                clock[0] = at(20)
                await reopened.remember_fact(
                    QUESTION, "C", valid_from=at(19), idempotency_key="r5",
                    corrects_id=later.claim_ids[0],
                )
                await check_gap(17)
                old = await reopened.recall_fact(QUESTION, valid_at=at(7), known_at=at(12))
                assert old.citations == (Citation(first.claim_ids[0], (first.event_id,)),)
                assert (await reopened.recall_fact(QUESTION, valid_at=at(19))).value == "C"
                clock[0] = at(21)
                restored = await reopened.remember_fact(
                    QUESTION, "D", valid_from=at(10), idempotency_key="r6",
                )
                await check_gap(9)
                direct = await reopened.recall_fact(QUESTION, valid_at=at(10))
                assert direct.value == "D"
                assert direct.citations == (Citation(restored.claim_ids[0], (restored.event_id,)),)

    asyncio.run(run())


def test_pr49_stale_plan_and_merge_record_are_cited_at_their_cutoffs(store):
    """Replay repository facts offline. Only arrival times are simulated."""
    draft = datetime.fromisoformat("2026-12-14T03:02:01Z")  # 739e83d5, plan.md
    merged = datetime.fromisoformat("2026-12-14T03:43:07Z")  # PR #49 merged_at
    tick = timedelta(seconds=1)
    question = "第 49 号合并请求是什么状态？"
    group = FactGroup(ScopeLevel.SESSION, claim_key="pr.49.state")

    async def run():
        async with store() as (engine, _, scope, clock):
            memory = await AgentMemory(
                configured(engine.repository, {question: group}), scope,
                require_delivery_guard=True,
            ).initialize()
            clock[0] = draft
            original = await memory.remember_fact(
                question, "草稿", valid_from=draft, idempotency_key="739e83d5/plan",
            )
            clock[0] = merged + tick
            stale = await memory.remember_fact(
                question, "草稿", valid_from=merged, idempotency_key="33a1add5/plan",
            )
            clock[0] = merged + 2 * tick
            actual = await memory.remember_fact(
                question, "已合并", valid_from=merged, idempotency_key="pull/49/merged_at",
                corrects_id=stale.claim_ids[0],
            )
            for valid, known, expected, source in (
                (draft, clock[0], "草稿", original),
                (merged, merged + tick, "草稿", stale),
                (merged, clock[0], "已合并", actual),
            ):
                answer = await memory.recall_fact(question, valid_at=valid, known_at=known)
                assert (answer.status, answer.value) == ("supported", expected)
                assert answer.citations == (Citation(source.claim_ids[0], (source.event_id,)),)

    asyncio.run(run())
