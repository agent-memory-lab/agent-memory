"""Deterministic full materialization; no models or unchecked standalone delivery."""

import json
from copy import deepcopy
from datetime import datetime

from ..serialization import to_jsonable
from .model import DerivedError, digest
from .project_index import project_key
from .question_contracts import ALGORITHM
from .question_delta import OPERATOR, evaluate
from .question_dependencies import bound_readset, classify
from .question_model import (
    AnswerStatus,
    CoverageFrontier,
    InputManifest,
    InputReference,
    QueryCoverage,
    QuestionCertificate,
    QuestionContent,
    QuestionInstance,
    RefreshPolicyRef,
    SourceBasis,
    TimeCoverage,
)


def budget(value, maximum):
    if (
        len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode())
        > maximum
    ):
        raise DerivedError("question_output_capacity")
    return value


def input_manifest(proof, snapshot_id):
    inputs = []
    for item in proof["candidates"]:
        inputs.append(InputReference("atom", item["id"], str(item["version"]), digest(item)))
    for item in proof["sources"]:
        inputs.append(
            InputReference(
                "source", item["source_event_id"], str(item["revision"] or 1), item["source_sha256"]
            )
        )
    for key, generation in proof["query_generations"].items():
        inputs.append(InputReference("query", key, str(generation), digest([key, generation])))
    return InputManifest(tuple(inputs), snapshot_id, ALGORITHM)


def _same_dependencies(snapshot, state, scope):
    """Require complete coverage and disjoint effects across the window.

    The latest invalidation alone can hide earlier changes. Compare the two
    fenced censuses after the delta evaluator has established log continuity.
    """
    definition = snapshot["definition"]
    old, new = snapshot["expected_head"]["proof"], snapshot["proof"]
    baseline = snapshot["delta_state"]
    if (
        not new["sources"]
        or snapshot["census"].snapshot.coverage.incomplete_reasons
        or not bound_readset(definition, scope)
        or old["query_generations"] != baseline["query_generations"]
        or old["subscription_sha256"] != new["subscription_sha256"]
        or old["publication_manifests"] != new["publication_manifests"]
        or baseline["signatures"] != state["signatures"]
    ):
        return False
    before = {row["id"]: row for row in old["candidates"]}
    after = {row["id"]: row for row in new["candidates"]}
    if before.keys() != after.keys():
        return False
    # Match the opaque change log emitted by project_index. A continuous
    # sequence alone does not explain a fallback barrier or a changed source.
    expected = set()
    for key, row in after.items():
        if before[key] != row:
            effect = classify(definition, scope, candidate_change=(before[key], row))
            if effect["classification"] != "predicate_disjoint":
                return False
            expected.add(("candidate", digest(before[key]), digest(row)))
    grants = {s["source_event_id"]: s["grant_version"] for s in old["sources"]}
    for source in new["sources"]:
        key = source["source_event_id"]
        if grants.get(key) != source["grant_version"]:
            expected.add(("grant", digest(key), digest("grant")))
    observed = set()
    for key, through in new["query_generations"].items():
        start = old["query_generations"][key]
        if start != through:
            for item in snapshot["change_logs"][key]["entries"]:
                if start < item["sequence"] <= through:
                    observed.add((item["reason"], item["before"], item["after"]))
    return expected == observed


def _same_wire(left, right):
    """Exact comparison against an already validated JSON tree (1 != True)."""
    if left is right:
        return True
    kind = type(left)
    if kind is not type(right):
        return False
    if kind is float:
        return left.hex() == right.hex()
    if kind is dict:
        if len(left) != len(right):
            return False
        for key, child in right.items():
            if type(key) is not str or key not in left:
                return False
            item = left[key]
            if item is not child and not _same_wire(item, child):
                return False
        return True
    if kind is list:
        if len(left) != len(right):
            return False
        for a, b in zip(left, right, strict=True):
            if a is not b and not _same_wire(a, b):
                return False
        return True
    return left == right


def materialize(contract, snapshot, *, _previous=None):
    """Pure oracle consumes an owned full census; service gates persistence/delivery."""
    census = snapshot["census"]
    result, delta_state, trace = evaluate(contract, snapshot, _owned=True)
    old_content = None
    if trace["compute_mode"] == "delta":
        old_content = _previous or QuestionContent.from_payload(snapshot["previous_content"])
    if old_content and _same_wire(snapshot["previous_content"]["instance"], snapshot["instance"]):
        instance = old_content.instance
    else:
        instance = QuestionInstance.from_payload(snapshot["instance"])
    manifest = input_manifest(snapshot["proof"], census.snapshot.id)
    generation_manifest = manifest
    generation_proof = dict(snapshot["proof"])
    if old_content:
        old_id = old_content.id
        header = snapshot["expected_head"]
        references = {(r.kind, r.id, r.revision): r for r in old_content.generation_manifest.inputs}
        references.update({(r.kind, r.id, r.revision): r for r in manifest.inputs})
        for kind, key, sha in (
            ("derived_content", old_id, header["content_sha256"]),
            (
                "derived_certificate",
                header["head"]["certificate_revision_id"],
                header["certificate_sha256"],
            ),
        ):
            ref = InputReference(kind, key, "1", sha)
            references[(kind, key, "1")] = ref
        if len(references) > instance.definition.max_dependencies:
            result, delta_state, trace = evaluate(contract, {**snapshot, "delta_state": None})
            trace["fallback_reason"] = "generation_dependency_capacity"
        else:
            generation_manifest = InputManifest(
                tuple(references.values()), census.snapshot.id, OPERATOR
            )
            # Cached group rows were actual generation inputs. Preserve their
            # complete flattened original safety census, including removed rows.
            for key, identity in (("sources", "source_event_id"), ("candidates", "id")):
                inherited = header["generation_proof"][key]
                merged = {item[identity]: item for item in inherited}
                merged.update({item[identity]: item for item in generation_proof[key]})
                generation_proof[key] = list(merged.values())
    support_candidates = {
        candidate["fact"]["id"]: candidate
        for row in result["rows"]
        for field in row["fields"]
        for candidate in field["candidates"]
    }
    spans = {}
    for candidate in support_candidates.values():
        for evidence in candidate["qualification"]["field_evidence"]:
            for branch in evidence["alternatives"]:
                for span in branch:
                    spans[digest(span)] = span
    support_spans = sorted(
        spans.values(), key=lambda s: (s["source_event_id"], s["start"], s["end"], s["quote"])
    )
    # Clock/snapshot coordinates certify this evaluation. They are never part of
    # reusable semantic content. Actual qualifier intervals and citations remain.
    result_metadata = {
        key: result[key]
        for key in (
            "snapshot_id",
            "input_fingerprint",
            "valid_at",
            "known_at",
            "next_transition_at",
        )
    }
    stable_result = {k: v for k, v in result.items() if k not in result_metadata}
    status = AnswerStatus(result["status"])
    value = {
        "question": result["question"],
        "answer_status": result["status"],
        "matched_ids": result["matched_ids"],
    }
    structure = {
        "result": stable_result,
        "processing_references": [to_jsonable(span) for span in census.processing_references],
        "citations": support_spans,
    }
    prior = snapshot.get("previous_content")
    reason = trace["fallback_reason"]
    old = None
    if prior and snapshot.get("generation_safe") and reason in {
        None, "time_transition", "coverage_recheck"
    }:
        old = old_content or _previous or QuestionContent.from_payload(prior)
    eligible = (
        old is not None
        and old.instance == instance
        and old.answer_status == status
        and status in {AnswerStatus.RESOLVED, AnswerStatus.EMPTY, AnswerStatus.UNKNOWN}
        and _same_dependencies(snapshot, delta_state, instance.definition.scope)
    )
    # The previous payload has already been fully parsed, validated and frozen.
    # Identical JSON under the same schema has the same canonical representation.
    # Otherwise construct and validate normally (including NFC normalization).
    if (
        eligible
        and old.renderer_version == ALGORITHM
        and (old.instance is instance or _same_wire(prior["instance"], snapshot["instance"]))
        and _same_wire(prior["value"], value)
        and _same_wire(prior["structure"], structure)
    ):
        content = old
    else:
        content = QuestionContent(
            instance, status, value, structure, ALGORITHM, None, generation_manifest
        )
    reused = eligible and (
        content is old
        or (
            old.value_digest == content.value_digest
            and old.structure_digest == content.structure_digest
        )
    )
    if reused:
        content = old
        generation_proof = snapshot["expected_head"]["generation_proof"]
        if reason is None:
            trace["compute_mode"] = "proof_reuse"
    next_transition = result_metadata["next_transition_at"]
    boundaries = [instance.context.expires_at]
    if (reused or trace["compute_mode"] != "full") and snapshot.get("generation_until"):
        boundaries.append(datetime.fromisoformat(snapshot["generation_until"]))
    boundaries.extend(
        t
        for t in (
            census.next_transition_at,
            datetime.fromisoformat(next_transition) if next_transition else None,
        )
        if t
    )
    until = min(boundaries)
    at = census.snapshot.context.valid_at
    if until <= at:
        raise DerivedError("derived_time_coverage_expired")
    frontier = CoverageFrontier("exact_units", {}, (snapshot["unit_id"],))
    publication = instance.definition.source_basis == SourceBasis.PUBLICATION_MANIFEST
    query = QueryCoverage(
        instance.definition.query_id,
        instance.definition.query_fingerprint,
        snapshot["proof"]["query_generations"][
            project_key(contract.fingerprint, census.snapshot.project_id)
        ],
        snapshot["proof"]["subscription_sha256"],
        contract.qualification_revision,
        instance.definition.source_basis,
        frontier,
        True,
        None,
        digest(list(census.publication_manifests)) if publication else None,
        True if publication else None,
    )
    support_ids = {span["source_event_id"] for span in support_spans}
    content_id = old_id if content is old_content else content.id
    certificate = QuestionCertificate(
        content_id,
        instance.id,
        instance.definition.scope,
        instance.definition.semantic_fingerprint,
        instance.context.fingerprint,
        manifest,
        frontier,
        query,
        tuple(
            i
            for i in manifest.inputs
            if (i.kind == "source" and i.id in support_ids)
            or (i.kind == "atom" and i.id in support_candidates)
        ),
        TimeCoverage(at, until, at, until),
        digest(snapshot["proof"]),
        snapshot["proof"]["epoch"],
        ALGORITHM,
        RefreshPolicyRef.from_payload(snapshot["refresh_policy"]),
        at,
    )
    certificate.validate_content_binding(content)
    body = prior if content is _previous else content.payload()
    proof = certificate.payload()
    payload = {
        "content": body,
        "content_id": content_id,
        "certificate": proof,
        "certificate_id": certificate._wire_id(proof),
        "next_transition_at": until.isoformat(),
        "result_metadata": result_metadata,
        "delta_state": delta_state,
        "trace": trace,
        "reused": reused,
        "generation_proof": generation_proof,
    }
    # Budget the exact wire objects we are about to return. Re-projecting the
    # entire tree from the frozen content here would do the same work twice.
    _response(content, certificate, snapshot["question_id"], result_metadata, trace, payload)
    return payload


def response(content, certificate, question_id, *, metadata=None, trace=None):
    """Budget the complete response, including qualifiers, lineage, status and refs."""
    payload = {
        "content": content.payload(),
        "content_id": content.id,
        "certificate": certificate.payload(),
        "certificate_id": certificate.id,
    }
    return _response(content, certificate, question_id, metadata, trace, payload)


def _response(content, certificate, question_id, metadata, trace, payload):
    body = payload["content"]
    proof = payload["certificate"]
    structure = body["structure"]
    result = dict(structure["result"])
    if metadata:
        result.update(deepcopy(metadata))
    # The protocol oracle remains explicitly known-scope. Runtime adds an actual
    # validated certificate without changing the semantic oracle's honesty flags.
    value = {
        "schema": "question-answer/1",
        "question_id": question_id,
        "instance_id": content.instance.id,
        "content_revision_id": payload["content_id"],
        "certificate_revision_id": payload["certificate_id"],
        "answer_status": content.answer_status.value,
        "availability_status": "valid",
        "refresh_status": "idle",
        "compute_mode": (trace or {}).get("compute_mode", "full"),
        "compute_trace": deepcopy(trace or {}),
        "model_calls": 0,
        "runtime_current_validated": True,
        "result": result,
        "citations": structure["citations"],
        "processing_references": structure["processing_references"],
        "generation_manifest": body["generation_manifest"],
        "validation_manifest": proof["validation_manifest"],
        "digests": _digests(content, certificate, structure["result"]),
        "coverage": proof["query_coverage"],
        "valid_until": certificate.time_coverage.valid_until.isoformat(),
    }
    return budget(value, content.instance.definition.max_output_bytes)


def check_time(head, at):
    start = datetime.fromisoformat(head["validated_at"])
    end = datetime.fromisoformat(head["next_transition_at"])
    if not start <= at < end:
        raise DerivedError("derived_time_coverage_expired")


def refresh_state(value):
    """Project internal scheduler outcomes onto the versioned independent axis."""
    if value in {"idle", "pending", "running", "retry", "deferred", "dead"}:
        return value
    return {"completed": "idle", "dirty": "pending", "superseded": "pending"}.get(value, "deferred")


def content_digests(content, certificate):
    """Pure business projection retains conditions, time, unknown and conflicts.

    Only explicit provenance fields are removed. Source/explanation consumers
    must also compare structure/support/validation and still validate safety.
    """
    return _digests(content, certificate, to_jsonable(content.structure["result"]))


def _digests(content, certificate, original):
    # Copy the path to field candidates only. Never edit or copy the large
    # qualification/evidence trees that are omitted from this one digest.
    result = dict(original)
    result.pop("processing_references", None)
    result["rows"] = []
    for row in original["rows"]:
        fields = []
        for field in row["fields"]:
            candidates = [
                {
                    k: v
                    for k, v in candidate["fact"].items()
                    if k not in {"id", "known_from", "known_to"}
                }
                for candidate in field["candidates"]
            ]
            fields.append({**field, "candidates": candidates})
        result["rows"].append({**row, "fields": fields})
    return dict(
        value=digest(result),
        structure=content.structure_digest,
        support=certificate.support_digest,
        generation=content.generation_manifest_digest,
        validation=certificate.validation_digest,
        safety=certificate.safety_fingerprint,
    )
