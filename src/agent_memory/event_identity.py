"""Payload identity for ordinary writes, independent of transport IDs and clocks."""

import json
from decimal import Decimal

from .domain import MemoryEvent, canonical_json


class EventIdempotencyConflict(ValueError):
    """The caller reused a key for a different event in the same partition."""


_EVIDENCE = "\nResult evidence:\n"


def tool_event_text(name: str, success: bool, evidence: str) -> str:
    summary = f"Tool {name} {'succeeded' if success else 'failed'}."
    return summary + (_EVIDENCE + evidence if evidence else "")


def _same_projection_source(stored: MemoryEvent, incoming: MemoryEvent) -> bool:
    # after_tool can enable display text on a retry. The original
    # observation, including arguments, result and claims, must still match.
    meta = stored.metadata
    call, name, ok = (meta.get(k) for k in ("tool_call_id", "tool_name", "success"))
    if (not isinstance(call, str) or not call or not isinstance(name, str)
            or type(ok) is not bool or not {"arguments", "result", "claims"} <= meta.keys()
            or not (stored.idempotency_key or "").endswith(f":after_tool:{call}")):
        return False
    if stored.event_type != ("agent.tool.completed" if ok else "agent.tool.failed"):
        return False
    summary = tool_event_text(name, ok, "")
    return stored.content == summary and incoming.content.startswith(summary + _EVIDENCE)


def _same_metadata(stored, incoming):
    left, right = canonical_json(stored), canonical_json(incoming)
    if left == right:
        return True
    # JSONB may expand an exponent to an integer. Compare numeric values
    # exactly, using a tuple (never produced by JSON arrays) to keep True != 1.
    def number(text):
        return (Decimal(text),)

    return json.loads(left, parse_int=number, parse_float=number) == json.loads(
        right, parse_int=number, parse_float=number,
    )


def check_event_payload(stored: MemoryEvent, incoming: MemoryEvent) -> None:
    # A caller-supplied content_hash may be stale, e.g. after dataclasses.replace.
    # Compare the JSON representation that is persisted, preserving bool vs int.
    if (stored.event_type != incoming.event_type or stored.actor != incoming.actor
            or stored.source_uri != incoming.source_uri
            or stored.schema_version != incoming.schema_version
            or stored.sensitivity != incoming.sensitivity
            or stored.retention_class != incoming.retention_class
            or not _same_metadata(stored.metadata, incoming.metadata)
            or (stored.content != incoming.content and not _same_projection_source(stored, incoming))):
        raise EventIdempotencyConflict("event idempotency conflict")
