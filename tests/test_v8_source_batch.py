"""Metadata-only source batches and isolated current-input full controls."""

import asyncio
import json
import os
from datetime import timedelta

import pytest
import test_project_admission_v7 as project
from test_question_runtime_v7 import ACTOR, fresh, register, runtime
from test_v8_question_refresh import _measure_refresh, _risk_census

from agent_memory.derived.model import DerivedError
from agent_memory.derived.question_service import QuestionService, _checked

store = project.store


class _CurrentOnly(QuestionService):
    """Test-only full control. Never request old content, delta rows or logs."""

    async def _baseline(self, uow, definition, proof, *, expected_head=None):
        head = expected_head
        if head is None:
            head = await uow.derived_get(self.scope, "question_head", definition["facet_id"])
        if head is not None:
            _checked(head, "question-head-proof/1")
        return dict(
            expected_head=head, generation_safe=False, generation_until=None,
            delta_state=None, previous_content=None, change_logs={},
        )


def _count_metadata_calls(monkeypatch, engine):
    cls = type(engine.repository.unit_of_work())
    calls = {"single": 0, "batch": 0}
    one, many = cls.derived_project_source_proof, cls.derived_project_source_proofs

    async def single(uow, *args):
        calls["single"] += 1
        return await one(uow, *args)

    async def batch(uow, *args):
        calls["batch"] += 1
        return await many(uow, *args)

    monkeypatch.setattr(cls, "derived_project_source_proof", single)
    monkeypatch.setattr(cls, "derived_project_source_proofs", batch)
    return calls


@pytest.mark.parametrize("risk_count", [1, 4, 16])
def test_source_batch_end_to_end(store, monkeypatch, request, risk_count):
    """Run once for correctness. Set AGENT_MEMORY_BATCH_PAIRS=8 for timing.
    Rotate four arms and mirror the next block.

    The current-only controls retain the head compare-and-swap, all current
    guards, full publication, and guarded readback. No invalid state is injected.
    """
    count = int(os.getenv("AGENT_MEMORY_BATCH_PAIRS", "1"))
    assert count == 1 or (count > 0 and count % 4 == 0)

    async def run():
        async with store() as (engine, _, scope, clock):
            base, status_id = await _risk_census(engine, scope, clock, monkeypatch, risk_count)
            services = {
                "scalar": base,
                "batch": QuestionService(base.admission, base.context, batch_source_proofs=True),
                "scalar_full": _CurrentOnly(base.admission, base.context),
                "batch_full": _CurrentOnly(base.admission, base.context, batch_source_proofs=True),
            }
            ids = {k: "project-a:risks-" + chr(65 + i) for i, k in enumerate(services)}
            initial = {}
            for arm, svc in services.items():
                await register(svc, "risks", question_id=ids[arm])
                initial[arm] = await fresh(
                    svc, clock, "risks", question_id=ids[arm], dedupe="init-" + arm
                )
                assert initial[arm]["answer_status"] == "resolved"
            calls = _count_metadata_calls(monkeypatch, engine)
            # Count actual logical content/certificate writes, independently of timing.
            # A put may update an existing key; distinguish it from new revisions.
            kinds = ("question_content", "question_certificate")
            seen = {
                arm: {
                    kinds[0]: {answer["content_revision_id"]},
                    kinds[1]: {answer["certificate_revision_id"]},
                }
                for arm, answer in initial.items()
            }
            async with engine.repository.unit_of_work() as uow:
                before_records = {kind: len(await uow.derived_records(scope, kind)) for kind in kinds}
            writes = []
            cls = type(engine.repository.unit_of_work())
            put = cls.derived_put

            async def observed(uow, scope, kind, identity, payload):
                if kind in kinds:
                    writes.append((kind, identity))
                return await put(uow, scope, kind, identity, payload)

            monkeypatch.setattr(cls, "derived_put", observed)
            trials = []
            for repeat in range(count):
                clock[0] += timedelta(seconds=120)
                async with engine.repository.unit_of_work() as uow:
                    row = await uow.get_admission_record(scope, status_id)
                    await base.admission._save(uow, row)
                arms = tuple(services)
                n = repeat % 4
                order = arms[n:] + arms[:n]
                if repeat % 8 >= 4:
                    order = order[::-1]
                result = {}
                for arm in order:
                    calls.update(single=0, batch=0)
                    writes.clear()
                    sample = await _measure_refresh(services[arm], ids[arm], repeat)
                    metrics, body, cert, proof, trace = sample
                    metrics.update(calls)
                    if arm.startswith("batch"):
                        assert calls["batch"] > 0 and calls["single"] == 0
                        rows_read = calls["batch"] * (risk_count * 2 + 1)
                        assert rows_read == metrics["source_proof_reads"]
                    else:
                        assert calls["single"] == metrics["source_proof_reads"]
                        assert calls["batch"] == 0
                    assert trace["groups_total"] == risk_count
                    if arm.endswith("_full"):
                        assert trace["compute_mode"] == "full"
                        assert trace["fallback_reason"] == "missing_baseline"
                        assert metrics["groups_evaluated"] == risk_count
                    else:
                        assert body.id == initial[arm]["content_revision_id"]
                        assert trace["compute_mode"] == "proof_reuse"
                        assert metrics["groups_evaluated"] == 0
                    expected = [(kinds[1], cert.id)]
                    if arm.endswith("_full"):
                        expected.insert(0, (kinds[0], body.id))
                    assert writes == expected
                    # Serialize only after the timed operation, with no raw values in JUnit.
                    for kind, value in zip(kinds, (body, cert)):
                        written = (kind, value.id) in writes
                        is_new = written and value.id not in seen[arm][kind]
                        metrics[kind + "_puts"] = int(written)
                        metrics[kind + "_new_revisions"] = int(is_new)
                        metrics[kind + "_logical_put_bytes"] = (
                            len(json.dumps(value.payload(), ensure_ascii=False,
                                           sort_keys=True, separators=(",", ":")).encode("utf-8"))
                            if written else 0
                        )
                        if written:
                            seen[arm][kind].add(value.id)
                    result[arm] = sample
                _, a, ac, sa, _ = result["scalar"]
                for _, b, bc, sb, _ in result.values():
                    assert a.value_digest == b.value_digest
                    assert a.structure_digest == b.structure_digest
                    assert ac.support_digest == bc.support_digest
                    assert ac.validation_manifest.inputs == bc.validation_manifest.inputs
                    assert ac.time_coverage.valid_until <= bc.time_coverage.valid_until
                    assert ac.query_coverage.query_generation == bc.query_coverage.query_generation
                    for key in ("sources", "candidates", "query_generations"):
                        assert sa[key] == sb[key]
                trials.append({arm: sample[0] for arm, sample in result.items()})
            # Verify distinct revision growth against the actual isolated backend.
            async with engine.repository.unit_of_work() as uow:
                for kind in kinds:
                    growth = len(await uow.derived_records(scope, kind)) - before_records[kind]
                    assert growth == sum(
                        metrics[kind + "_new_revisions"]
                        for trial in trials for metrics in trial.values()
                    )
            return trials

    request.node.user_properties.append((
        "batch_refresh", json.dumps({"groups": risk_count, "trials": asyncio.run(run())}),
    ))


def test_project_batch_metadata_matches_single_missing_scope_and_retained_document(store, request):
    import sqlite3
    from dataclasses import replace

    async def run():
        async with store() as (engine, _, scope, clock):
            svc = runtime(engine, scope, clock)
            for key in ("b", "a"):
                await project.stage(svc.admission, scope, identity=key)
            async with engine.repository.unit_of_work() as uow:
                ids = ("b", "missing", "a")
                scalar = {
                    key: await uow.derived_project_source_proof(scope, key) for key in ids
                }
                assert scalar["b"]["document_head_sha256"]
                assert scalar["missing"] is None
                connection = uow.connection
                # The SQLite UoW exposes a worker proxy, not a raw connection.
                sqlite = request.node.callspec.params["store"] == "sqlite"
                columns = set()

                def metadata_only(action, table, column, *_):
                    if action != sqlite3.SQLITE_READ or table != "events":
                        return sqlite3.SQLITE_OK
                    columns.add(column)
                    if column not in {
                        "id", "content_hash", "metadata_json", "archived_at", "partition_key",
                    }:
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK

                if sqlite:
                    connection.set_authorizer(metadata_only)
                try:
                    many = uow.derived_project_source_proofs
                    rows = await many(scope, ids)
                    if sqlite:
                        assert {"content_hash", "metadata_json"} <= columns
                    assert rows == scalar and tuple(rows) == ids
                    rows["a"]["source_sha256"] = "tampered"
                    assert await many(scope, ids) == scalar
                    assert await many(scope, ()) == {}
                    other = replace(scope, session_id="other")
                    assert await many(other, ids) == dict.fromkeys(ids)
                    for bad in (("a", "a"), (1,), ("",), tuple(map(str, range(129)))):
                        with pytest.raises(DerivedError, match="invalid_project_source_batch"):
                            await many(scope, bad)
                finally:
                    if sqlite:
                        connection.set_authorizer(None)

    asyncio.run(run())


def test_source_batch_requires_explicit_opt_in_and_capable_backend(store, monkeypatch):
    from test_v8_question_refresh import setup

    async def run():
        async with store() as (engine, _, scope, clock):
            svc, _, _ = await setup(engine, scope, clock)
            with pytest.raises(DerivedError, match="question_source_batch_option_invalid"):
                runtime(engine, scope, clock, batch_source_proofs=1)
            batched = QuestionService(svc.admission, svc.context, batch_source_proofs=True)
            calls = _count_metadata_calls(monkeypatch, engine)
            answer = await svc.read("project-a:owner", actor=ACTOR)
            assert calls["batch"] == 0 and calls["single"] > 0
            single_reads = calls["single"]
            calls.update(single=0)
            assert await batched.read("project-a:owner", actor=ACTOR) == answer
            assert calls["single"] == 0 and calls["batch"] * 2 == single_reads
            cls = type(engine.repository.unit_of_work())
            monkeypatch.setattr(cls, "derived_project_source_proofs", None)
            assert await batched.read("project-a:owner", actor=ACTOR) == answer
            assert calls["single"] == single_reads

    asyncio.run(run())


@pytest.mark.parametrize("change", ["missing", "swapped", "truncated", "revoke", "expiry"])
def test_batch_rechecks_controls_between_bodies_and_rolls_back(store, monkeypatch, change):
    from test_v8_question_refresh import setup

    async def run():
        async with store() as (engine, _, scope, clock):
            base, _, initial = await setup(engine, scope, clock)
            svc = QuestionService(base.admission, base.context, batch_source_proofs=True)
            cls = type(engine.repository.unit_of_work())
            original = cls.derived_project_source_proofs
            get = cls.derived_get
            bodies = []

            async def observe(uow, owner, kind, identity):
                result = await get(uow, owner, kind, identity)
                if kind in {"question_content", "question_certificate"}:
                    bodies.append(kind)
                if kind == "question_content" and change == "revoke":
                    grant = await get(uow, owner, "grant", "source")
                    await uow.derived_put(owner, "grant", "source", {**grant, "revoked": True})
                return result

            async def changed(uow, owner, ids):
                result = await original(uow, owner, ids)
                if bodies:
                    if change == "missing":
                        result["source"] = None
                    elif change == "swapped":
                        result["source"] = result["second"]
                    elif change == "truncated":
                        result.pop("source")
                    elif change == "expiry":
                        clock[0] += timedelta(days=11)
                return result

            with monkeypatch.context() as patch:
                patch.setattr(cls, "derived_get", observe)
                patch.setattr(cls, "derived_project_source_proofs", changed)
                with pytest.raises(DerivedError):
                    await svc.read("project-a:owner", actor=ACTOR)
            assert bodies == ["question_content"]
            if change != "expiry":
                answer = await svc.read("project-a:owner", actor=ACTOR)
                assert answer["content_revision_id"] == initial["content_revision_id"]

    asyncio.run(run())


def test_batch_publication_rechecks_original_source_and_rolls_back(store, monkeypatch):
    from test_question_runtime_v7 import lease_snapshot
    from test_v8_question_refresh import grant, setup

    async def run():
        async with store() as (engine, _, scope, clock):
            base, _, initial = await setup(engine, scope, clock)
            svc = QuestionService(base.admission, base.context, batch_source_proofs=True)
            await grant(svc, 1)
            _, lease, snapshot, output = await lease_snapshot(svc, clock)
            assert output["reused"]
            cls = type(engine.repository.unit_of_work())
            put, many = cls.derived_put, cls.derived_project_source_proofs
            wrote = []

            async def track(uow, owner, kind, key, payload):
                await put(uow, owner, kind, key, payload)
                if kind == "question_certificate":
                    wrote.append(key)

            async def changed(uow, owner, ids):
                result = await many(uow, owner, ids)
                if wrote:
                    result["source"] = None
                return result

            with monkeypatch.context() as patch:
                patch.setattr(cls, "derived_put", track)
                patch.setattr(cls, "derived_project_source_proofs", changed)
                with pytest.raises(DerivedError, match="question_original_generation_changed"):
                    await svc.publish(lease.task, snapshot, output)
            assert wrote == [output["certificate_id"]]
            async with engine.repository.unit_of_work() as uow:
                assert not await uow.derived_get(scope, "question_certificate", wrote[0])
                assert await uow.derived_get(
                    scope, "question_certificate", initial["certificate_revision_id"]
                )
            await svc.publish(lease.task, snapshot, output)
            await svc.queue.complete(lease)
            current = await svc.read("project-a:owner", actor=ACTOR)
            assert current["certificate_revision_id"] == wrote[0]

    asyncio.run(run())
