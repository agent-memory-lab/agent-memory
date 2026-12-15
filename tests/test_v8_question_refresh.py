"""R11. Refresh certificates only for fully witnessed, irrelevant changes."""

import asyncio
from datetime import datetime, timedelta

import pytest
import test_project_admission_v7 as project
from test_question_runtime_v7 import ACTOR, fresh, lease_snapshot, register, runtime

from agent_memory.derived.model import DerivedError, ProcessingGrant, digest
from agent_memory.derived.project_index import project_key

store = project.store


async def grant(svc, version, **changes):
    await svc.grant(
        ProcessingGrant("source", (ACTOR,), ("project_questions",), **changes),
        expected_version=version,
    )


async def setup(engine, scope, clock, question="owner", **status):
    svc = runtime(engine, scope, clock)
    owner = await project.stage(svc.admission, scope)
    await project.qualify(svc.admission, *owner)
    other = await project.stage(
        svc.admission, scope, identity="second", predicate="project.status", value="active",
        **status,
    )
    await project.qualify(svc.admission, *other)
    await register(svc, question)
    return svc, other[2], await fresh(svc, clock, question)


def test_disjoint_change_updates_certificate_without_writing_content(store, monkeypatch):
    async def run():
        async with store() as (engine, _, scope, clock):
            svc, key, first = await setup(engine, scope, clock)
            writes = []
            cls = type(engine.repository.unit_of_work())
            put = cls.derived_put

            async def observed(self, scope, kind, identity, payload):
                writes.append(kind)
                return await put(self, scope, kind, identity, payload)

            monkeypatch.setattr(cls, "derived_put", observed)

            async def touch():
                async with engine.repository.unit_of_work() as uow:
                    await svc.admission._save(uow, await uow.get_admission_record(scope, key))

            await touch()
            second = await fresh(svc, clock, dedupe="disjoint")
            assert second["compute_mode"] == "proof_reuse"
            assert second["compute_trace"]["groups_evaluated"] == 0
            assert second["generation_manifest"] == first["generation_manifest"]
            assert second["certificate_revision_id"] != first["certificate_revision_id"]
            assert "question_certificate" in writes and "question_content" not in writes

            # The last write alone cannot certify the entire interval.
            await touch()
            await touch()
            third = await fresh(svc, clock, dedupe="unproved")
            assert third["compute_mode"] != "proof_reuse"
            assert third["content_revision_id"] != second["content_revision_id"]

    asyncio.run(run())


def test_repeated_renewals_do_not_bridge_revoke_and_regrant(store):
    async def run():
        async with store() as (engine, _, scope, clock):
            svc, _, first = await setup(engine, scope, clock)
            for version in (1, 2):
                await grant(svc, version)
                renewed = await fresh(svc, clock, dedupe=f"renew-{version}")
                assert renewed["compute_mode"] == "proof_reuse"
                assert renewed["content_revision_id"] == first["content_revision_id"]
            await grant(svc, 3, revoked=True)
            with pytest.raises(DerivedError, match="processing_denied"):
                await svc.read("project-a:owner", actor=ACTOR)
            await grant(svc, 4)
            _, lease, snapshot, prepared = await lease_snapshot(svc, clock, dedupe="regrant")
            assert snapshot["previous_content"] is snapshot["delta_state"] is None
            assert prepared["trace"]["compute_mode"] == "full"
            await svc.publish(lease.task, snapshot, prepared)
            await svc.queue.complete(lease)
            current = await svc.read("project-a:owner", actor=ACTOR)
            assert current["content_revision_id"] != first["content_revision_id"]

    asyncio.run(run())


def test_empty_scope_does_not_carry_a_negative_answer_forward(store):
    async def run():
        async with store() as (engine, _, scope, clock):
            svc, _, first = await setup(engine, scope, clock, "commitments")
            assert first["answer_status"] == "empty"
            await grant(svc, 1)
            second = await fresh(svc, clock, "commitments", dedupe="empty")
            assert second["compute_mode"] == "full"
            assert second["compute_trace"]["fallback_reason"] == "coverage_recheck"
            assert second["content_revision_id"] == first["content_revision_id"]
            assert second["certificate_revision_id"] != first["certificate_revision_id"]
            await project.stage(
                svc.admission, scope, identity="new", subject="promise-1",
                membership="promise-a", predicate="commitment.action", value="ship",
            )
            pending = await fresh(svc, clock, "commitments", dedupe="pending")
            assert pending["answer_status"] == "incomplete"

    asyncio.run(run())


def test_unrelated_expiry_rechecks_coverage_before_deduplicating_content(store):
    async def run():
        async with store() as (engine, _, scope, clock):
            boundary = clock[0] + timedelta(hours=1)
            svc, _, first = await setup(engine, scope, clock, valid_from=boundary)
            assert datetime.fromisoformat(first["valid_until"]) == boundary
            clock[0] = boundary
            second = await fresh(svc, clock, dedupe="expired")
            assert second["compute_mode"] == "full"
            assert second["digests"]["value"] == first["digests"]["value"]
            assert second["compute_trace"]["fallback_reason"] == "time_transition"
            assert second["content_revision_id"] == first["content_revision_id"]
            assert second["certificate_revision_id"] != first["certificate_revision_id"]

    asyncio.run(run())


@pytest.mark.parametrize("damage", ["gap", "malformed", "unexplained"])
def test_unproved_route_change_never_renews_content(store, damage):
    async def run():
        async with store() as (engine, _, scope, clock):
            svc, _, first = await setup(engine, scope, clock)
            await grant(svc, 1)
            async with engine.repository.unit_of_work() as uow:
                key = project_key(project.CONTRACT.fingerprint, "project-a")
                log = await uow.derived_get(scope, "question_change_log", key)
                if damage == "gap":
                    log["entries"].pop()
                elif damage == "malformed":
                    log["entries"][-1].pop("before")
                else:
                    log["entries"][-1]["reason"] = "barrier"
                log["sha256"] = digest({k: v for k, v in log.items() if k != "sha256"})
                await uow.derived_put(scope, "question_change_log", key, log)
            second = await fresh(svc, clock, dedupe="gap")
            if damage != "unexplained":
                assert second["compute_trace"]["fallback_reason"] == "change_log_gap"
                assert second["compute_mode"] == "full"
            assert second["compute_mode"] != "proof_reuse"
            assert second["content_revision_id"] != first["content_revision_id"]

    asyncio.run(run())
