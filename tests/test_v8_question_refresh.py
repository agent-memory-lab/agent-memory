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


def test_registered_proof_reuse_against_same_census_full_oracle(store, request):
    """Compare computation, not a bypass of the current census or publish guard.

    The forced-full control is a pure evaluation of the same owned snapshot;
    its altered optimization fields must never be published. Both paths use
    the current source, grant, range and query coverage from the real store.
    """
    import json
    from time import perf_counter_ns

    from agent_memory.derived.question_model import QuestionContent, QuestionCertificate

    async def run():
        async with store() as (engine, _, scope, clock):
            svc, key, initial = await setup(engine, scope, clock)
            results = []

            async def compare(name, expected_mode, previous_id):
                clock[0] += timedelta(microseconds=100)
                await svc.request("project-a:owner", actor=ACTOR, dedupe_key=name)
                lease = await svc.queue.claim("paired-refresh", lease_seconds=30)
                assert lease
                snapshot = await svc.snapshot(lease.task)
                control = {**snapshot, "delta_state": None, "previous_content": None,
                           "generation_safe": False, "generation_until": None, "change_logs": {}}

                # Alternate execution order to avoid a fixed warmup advantage.
                arms = (("optimized", snapshot), ("full", control))
                if len(results) % 2:
                    arms = arms[::-1]
                prepared, elapsed = {}, {}
                for label, inputs in arms:
                    start = perf_counter_ns()
                    prepared[label] = svc.prepare(inputs)
                    elapsed[label] = perf_counter_ns() - start

                optimized, full = prepared["optimized"], prepared["full"]
                a, b = [QuestionContent.from_payload(p["content"]) for p in (optimized, full)]
                ac, bc = [QuestionCertificate.from_payload(p["certificate"]) for p in (optimized, full)]
                ac.validate_content_binding(a)
                bc.validate_content_binding(b)
                assert a.value_digest == b.value_digest
                assert a.structure_digest == b.structure_digest
                assert ac.support_digest == bc.support_digest
                assert ac.validation_manifest == bc.validation_manifest
                assert ac.query_coverage == bc.query_coverage
                assert ac.safety_fingerprint == bc.safety_fingerprint
                assert ac.time_coverage.valid_until <= bc.time_coverage.valid_until
                assert full["trace"]["compute_mode"] == "full"
                assert not full["reused"]
                assert full["trace"]["groups_evaluated"] == full["trace"]["groups_total"] > 0
                assert optimized["trace"]["compute_mode"] == expected_mode
                if expected_mode == "proof_reuse":
                    assert optimized["reused"] and a.id == previous_id
                    assert optimized["trace"]["groups_evaluated"] == 0
                else:
                    assert not optimized["reused"] and a.id != previous_id
                    assert optimized["trace"]["groups_evaluated"] == full["trace"]["groups_evaluated"]

                # Only the genuine unmodified snapshot may cross the publish boundary.
                await svc.publish(lease.task, snapshot, optimized)
                await svc.queue.complete(lease)
                current = await svc.read("project-a:owner", actor=ACTOR)
                assert current["content_revision_id"] == a.id
                assert current["certificate_revision_id"] == ac.id
                assert current["answer_status"] == "resolved"
                assert current["model_calls"] == 0
                results.append(dict(
                    scenario=name, mode=expected_mode,
                    optimized_groups=optimized["trace"]["groups_evaluated"],
                    full_groups=full["trace"]["groups_evaluated"],
                    optimized_prepare_ns=elapsed["optimized"], full_prepare_ns=elapsed["full"],
                ))
                return current

            async with engine.repository.unit_of_work() as uow:
                await svc.admission._save(uow, await uow.get_admission_record(scope, key))
            disjoint = await compare("paired-disjoint", "proof_reuse", initial["content_revision_id"])
            assert disjoint["certificate_revision_id"] != initial["certificate_revision_id"]

            await grant(svc, 1)
            renewed = await compare("paired-renew", "proof_reuse", disjoint["content_revision_id"])
            assert renewed["certificate_revision_id"] != disjoint["certificate_revision_id"]

            await grant(svc, 2, revoked=True)
            with pytest.raises(DerivedError, match="processing_denied"):
                await svc.read("project-a:owner", actor=ACTOR)
            await grant(svc, 3)
            await compare("paired-regrant", "full", renewed["content_revision_id"])

            # Keep sanitized counters in the JUnit archive. These are pure
            # operator times, not end-to-end, real-model or billing measurements.
            request.node.user_properties.append((
                "registered_refresh_pair", json.dumps(results, sort_keys=True)
            ))

    asyncio.run(run())


@pytest.mark.parametrize("risk_count", [4, 16])
def test_registered_proof_reuse_scaled_real_census(store, monkeypatch, request, risk_count):
    """Paired operator measurements with independent real admitted risk groups.

    Never publish the forced-full oracle. No timing threshold in CI: record
    repeated paired measurements, and require semantic/safety equivalence.
    """
    import json
    from dataclasses import replace
    from statistics import median
    from time import perf_counter_ns

    from agent_memory.derived.question_model import QuestionContent, QuestionCertificate

    subjects = tuple(f"risk-{i}" for i in range(risk_count))
    monkeypatch.setattr(project, "AUTHORITY", replace(
        project.AUTHORITY, subjects=project.AUTHORITY.subjects + subjects))
    monkeypatch.setattr(project, "MEMBERSHIPS", project.MEMBERSHIPS + tuple(
        project.ProjectMembership("bind-" + subject, "registry/1", "project-a", subject)
        for subject in subjects))

    async def run():
        async with store() as (engine, _, scope, clock):
            svc = runtime(engine, scope, clock)
            status = await project.stage(svc.admission, scope, identity="status",
                                         predicate="project.status", value="active")
            await project.qualify(svc.admission, *status)
            for subject in subjects:
                for predicate, value in (("risk.label", subject), ("risk.state", "open")):
                    item = await project.stage(
                        svc.admission, scope, identity=subject + "-" + predicate,
                        subject=subject, membership="bind-" + subject,
                        predicate=predicate, value=value,
                    )
                    await project.qualify(svc.admission, *item)
            await register(svc, "risks")
            initial = await fresh(svc, clock, "risks")
            assert initial["answer_status"] == "resolved"
            assert len(initial["result"]["rows"]) == risk_count

            async with engine.repository.unit_of_work() as uow:
                await svc.admission._save(uow, await uow.get_admission_record(scope, status[2]))
            clock[0] += timedelta(microseconds=100)
            await svc.request("project-a:risks", actor=ACTOR, dedupe_key="scaled-disjoint")
            lease = await svc.queue.claim("scaled-pair", lease_seconds=30)
            assert lease
            snapshot = await svc.snapshot(lease.task)
            control = {**snapshot, "delta_state": None, "previous_content": None,
                       "generation_safe": False, "generation_until": None, "change_logs": {}}

            elapsed = {"optimized": [], "full": []}
            for repeat in range(6):
                arms = (("optimized", snapshot), ("full", control))
                if repeat % 2:
                    arms = arms[::-1]
                prepared = {}
                for label, inputs in arms:
                    start = perf_counter_ns()
                    prepared[label] = svc.prepare(inputs)
                    elapsed[label].append(perf_counter_ns() - start)
                optimized, full = prepared["optimized"], prepared["full"]
                a, b = [QuestionContent.from_payload(p["content"]) for p in (optimized, full)]
                ac, bc = [QuestionCertificate.from_payload(p["certificate"]) for p in (optimized, full)]
                ac.validate_content_binding(a)
                bc.validate_content_binding(b)
                assert a.value_digest == b.value_digest
                assert a.structure_digest == b.structure_digest
                assert ac.support_digest == bc.support_digest
                assert ac.validation_manifest == bc.validation_manifest
                assert ac.query_coverage == bc.query_coverage
                assert ac.safety_fingerprint == bc.safety_fingerprint
                assert ac.time_coverage.valid_until <= bc.time_coverage.valid_until
                assert a.id == initial["content_revision_id"]
                assert optimized["reused"] and not full["reused"]
                assert optimized["trace"]["compute_mode"] == "proof_reuse"
                assert full["trace"]["compute_mode"] == "full"
                assert optimized["trace"]["groups_total"] == full["trace"]["groups_total"] == risk_count
                assert optimized["trace"]["groups_evaluated"] == 0
                assert full["trace"]["groups_evaluated"] == risk_count

            await svc.publish(lease.task, snapshot, optimized)
            await svc.queue.complete(lease)
            current = await svc.read("project-a:risks", actor=ACTOR)
            assert current["content_revision_id"] == initial["content_revision_id"]
            assert current["certificate_revision_id"] != initial["certificate_revision_id"]
            assert current["answer_status"] == "resolved"
            assert current["model_calls"] == 0
            request.node.user_properties.append(("registered_refresh_scale", json.dumps({
                "groups": risk_count, "repeats": 6,
                "optimized_groups": 0, "full_groups": risk_count,
                "optimized_prepare_ns": elapsed["optimized"],
                "full_prepare_ns": elapsed["full"],
                "optimized_median_ns": median(elapsed["optimized"]),
                "full_median_ns": median(elapsed["full"]),
            }, sort_keys=True)))

    asyncio.run(run())


def test_proof_reuse_parses_previous_content_once_per_prepare(store, monkeypatch):
    """Recheck the current input on every call, even for an unchanged snapshot."""
    from agent_memory.derived.question_model import QuestionContent

    async def run():
        async with store() as (engine, _, scope, clock):
            svc, _, _ = await setup(engine, scope, clock)
            await grant(svc, 1)
            _, lease, snapshot, baseline = await lease_snapshot(svc, clock, dedupe="parse-once")
            assert baseline["trace"]["compute_mode"] == "proof_reuse"
            parse = QuestionContent.from_payload
            parsed = []

            def observe(payload):
                parsed.append(payload)
                return parse(payload)

            with monkeypatch.context() as patch:
                patch.setattr(QuestionContent, "from_payload", staticmethod(observe))
                for _ in range(2):
                    parsed.clear()
                    assert svc.prepare(snapshot) == baseline
                    assert len(parsed) == 1 and parsed[0] == snapshot["previous_content"]
            changed = {**snapshot, "previous_content": {
                **snapshot["previous_content"], "schema": "question-content/unsupported"
            }}
            with pytest.raises(DerivedError, match="unsupported_question_contract"):
                svc.prepare(changed)
            assert svc.prepare(snapshot) == baseline
            await svc.publish(lease.task, snapshot, baseline)
            await svc.queue.complete(lease)

    asyncio.run(run())


def test_structure_digest_is_local_to_one_frozen_content(monkeypatch):
    from test_question_model_v7 import certificate, content

    from agent_memory.derived import question_model

    payload = content(structure={"blocks": [{"text": "café", "ids": [4, 2]}]}).payload()
    expected = digest(payload["structure"])
    calls = []

    def observe(value):
        if value == payload["structure"]:
            calls.append(value)
        return digest(value)

    with monkeypatch.context() as patch:
        patch.setattr(question_model, "digest", observe)
        current = question_model.QuestionContent.from_payload(payload)
        proof = certificate(content_revision_id=current.id)
        proof.validate_content_binding(current)
        assert current.structure_digest == expected and current.payload() == payload
        assert len(calls) == 1

    # A new wire snapshot must not inherit the old object's digest. Mutation of
    # the caller's JSON must not change the snapshot already under validation.
    payload["structure"]["blocks"][0]["ids"].reverse()
    changed = question_model.QuestionContent.from_payload(payload)
    assert changed.structure_digest == digest(payload["structure"]) != expected
    proof.validate_content_binding(current)
    with pytest.raises(DerivedError, match="question_certificate_content_mismatch"):
        proof.validate_content_binding(changed)

    # Even a forced attribute replacement cannot carry the old digest forward.
    object.__setattr__(current, "structure", changed.structure)
    with pytest.raises(DerivedError, match="question_certificate_content_mismatch"):
        proof.validate_content_binding(current)


def test_proof_renewal_owns_one_canonical_body_and_checks_each_attempt(store, monkeypatch):
    from agent_memory.derived.question_model import QuestionContent

    async def run():
        async with store() as (engine, _, scope, clock):
            svc, _, _ = await setup(engine, scope, clock)
            await grant(svc, 1)
            _, lease, snapshot, baseline = await lease_snapshot(svc, clock, dedupe="one-body")
            assert baseline["reused"]
            calls = []
            validate = QuestionContent.__post_init__

            def record(self):
                calls.append(self)
                validate(self)

            with monkeypatch.context() as patch:
                patch.setattr(QuestionContent, "__post_init__", record)
                prepared = svc.prepare(snapshot)
                assert prepared == baseline
                assert len(calls) == 1

            prepared["content"]["structure"]["result"]["rows"].clear()
            prepared["delta_state"]["rows"].clear()
            prepared["generation_proof"]["sources"].clear()
            assert svc.prepare(snapshot) == baseline
            with pytest.raises(DerivedError, match="derived_output_invalid"):
                await svc.publish(lease.task, snapshot, prepared)
            await svc.publish(lease.task, snapshot, baseline)
            await svc.queue.complete(lease)
    asyncio.run(run())


def test_proof_wire_comparison_and_snapshot_alias_isolation():
    from agent_memory.derived.question_materialize import _same_wire
    from agent_memory.derived.question_service import _own_snapshot

    nested = [{"item": -0.0}]
    assert _same_wire(nested, [{"item": -0.0}])
    for other in (0.0, 0, False, "0"):
        assert not _same_wire(nested, [{"item": other}])
    assert not _same_wire(nested, tuple(nested))
    assert not _same_wire([True], [1])
    original = {"first": nested, "second": nested, "opaque": (nested,)}
    copied = _own_snapshot(original, {})
    assert copied == original
    assert copied["first"] is copied["second"] is copied["opaque"][0]
    copied["first"][0]["item"] = 3
    assert nested[0]["item"] == 0.0
    nested.clear()
    assert copied["second"] == [{"item": 3}]


def test_decoded_structure_keeps_strict_wire_checks_and_isolation():
    from test_question_model_v7 import content

    from agent_memory.derived.question_model import QuestionContent

    wire = content(structure={"notes": ["café", 0.0]}).payload()
    baseline = QuestionContent.from_payload(wire)
    wire["structure"]["notes"] = ["cafe\u0301", -0.0]
    decoded = QuestionContent.from_payload(wire)
    assert decoded.id == baseline.id
    assert decoded.payload() == baseline.payload()
    wire["structure"]["notes"].clear()
    decoded.payload()["structure"]["notes"].clear()
    assert decoded.payload() == baseline.payload()

    for invalid in ((1,), {1: "stringified key"}, float("nan"), 2**63, "x" * 65537):
        wire["structure"]["notes"] = [invalid]
        with pytest.raises(DerivedError):
            QuestionContent.from_payload(wire)


def test_prior_content_and_delta_aliases_do_not_escape_prepare(store):
    async def run():
        async with store() as (engine, _, scope, clock):
            svc, _, _ = await setup(engine, scope, clock)
            await grant(svc, 1)
            _, lease, snapshot, baseline = await lease_snapshot(svc, clock, dedupe="alias")
            rows = snapshot["previous_content"]["structure"]["result"]["rows"]
            for row in rows:
                assert snapshot["delta_state"]["rows"][row["id"]] == row
                snapshot["delta_state"]["rows"][row["id"]] = row
            prepared = svc.prepare(snapshot)
            assert prepared == baseline
            prepared["content"]["structure"]["result"]["rows"][0]["fields"].clear()
            assert prepared["delta_state"] == baseline["delta_state"]
            assert svc.prepare(snapshot) == baseline
            await svc.publish(lease.task, snapshot, baseline)
            await svc.queue.complete(lease)

    asyncio.run(run())


def test_question_content_wire_preserves_key_order_and_rejects_nonfinite():
    from test_question_model_v7 import content

    from agent_memory.derived.question_model import QuestionContent

    wire = content().payload()
    wire["structure"] = {"z": 1, "a": {"d": 3, "b": 4}}
    projected = QuestionContent.from_payload(wire).payload()["structure"]
    assert list(projected) == ["a", "z"] and list(projected["a"]) == ["b", "d"]
    for invalid in (float("inf"), float("nan")):
        wire["structure"] = {"bad": invalid}
        with pytest.raises(DerivedError, match="invalid_question_json_type"):
            QuestionContent.from_payload(wire)


def test_unusable_baseline_does_not_require_valid_prior_content(store):
    from copy import deepcopy

    async def run():
        async with store() as (engine, _, scope, clock):
            svc, _, _ = await setup(engine, scope, clock)
            await grant(svc, 1)
            _, _, snapshot, _ = await lease_snapshot(svc, clock, dedupe="invalid-history")
            assert snapshot["generation_safe"]
            snapshot["delta_state"] = {"schema": "old"}
            intact = svc.prepare(snapshot)
            assert intact["trace"]["fallback_reason"] == "incompatible_baseline"
            for bad_time in (False, True):
                damaged = deepcopy(snapshot)
                prior = damaged["previous_content"]
                if bad_time:
                    prior["instance"]["context"]["expires_at"] = "0001-01-01T00:00:00+08:00"
                else:
                    prior["structure"]["broken"] = ["\ud800"]
                assert svc.prepare(damaged) == intact

    asyncio.run(run())
