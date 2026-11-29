"""Bind retries to their original request while keeping each selection immutable."""

from dataclasses import asdict, replace
from uuid import NAMESPACE_URL, UUID, uuid5

from ..domain import FeedbackStatus, canonical_json


def request_bundle_id(query, group=None, contract=None, tokenizer=None):
    identity = [asdict(query), asdict(group) if group else None, contract, tokenizer]
    return str(uuid5(NAMESPACE_URL, "agent-memory:retrieval:" + canonical_json(identity)))


def _selection(payload):
    return canonical_json(
        [
            payload.get(key)
            for key in (
                "returned_memory_ids",
                "returned_versions",
                "candidate_count",
                "selected_count",
                "token_estimate",
                "truncated",
                "delivery_stage",
            )
        ]
    )


async def persist_trace(uow, trace):
    if trace.idempotency_key is None:
        await uow.save_retrieval_trace(trace)
        return trace.bundle_id
    # Both native adapters serialize this key until the transaction commits.
    existing = await uow.find_feedback_by_idempotency(trace.scope, "retrieval", trace.request_id)
    if existing is not None:
        if existing["id"] != trace.bundle_id:
            raise ValueError("retrieval request_id already bound to another or legacy request")
        selection = _selection(asdict(trace))
        if (
            existing["feedback_status"] == FeedbackStatus.ACCEPTED
            and _selection(existing["payload"]) == selection
        ):
            return trace.bundle_id
        # A retry may see a correction or an erase. Decisions made against the
        # first trace must keep resolving to their original evidence selection.
        revision = str(uuid5(UUID(trace.bundle_id), selection))
        while (previous := await uow.find_feedback_record(revision, "retrieval")) is not None:
            if previous["partition_key"] != trace.scope.partition_key():
                raise ValueError("retrieval trace identity conflict")
            if previous["feedback_status"] == FeedbackStatus.INVALIDATED:
                # A second scope-wide erase can invalidate even an empty selection.
                revision = str(uuid5(UUID(revision), "after-invalidation"))
                continue
            if (
                previous["feedback_status"] == FeedbackStatus.ACCEPTED
                and _selection(previous["payload"]) == selection
            ):
                return revision
            raise ValueError("retrieval trace identity conflict")
        trace = replace(trace, bundle_id=revision, idempotency_key=None)
    await uow.save_retrieval_trace(trace)
    return trace.bundle_id
