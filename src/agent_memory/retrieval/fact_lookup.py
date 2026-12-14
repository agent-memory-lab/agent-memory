"""Host-registered point reads of a single native fact group."""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from types import MappingProxyType
from typing import Protocol

from ..consolidation.admission import fact_slot_key
from ..domain import Citation, Claim, MemoryBundle, MemoryScope, ScopeLevel, canonical_json

FACT_EVENT = "agent.memory.registered-fact"
CORRECTION_PREFIX = FACT_EVENT + ".correction."


def is_fact_event(event_type: str) -> bool:
    return event_type == FACT_EVENT or event_type.startswith(CORRECTION_PREFIX)


@dataclass(frozen=True, slots=True)
class FactGroup:
    """Use the same scope level and identity as the writer of this attribute."""

    scope_level: ScopeLevel
    subject_id: str = ""
    predicate: str = ""
    claim_key: str = ""
    value_template: str | None = None

    def __post_init__(self):
        if not isinstance(self.scope_level, ScopeLevel):
            raise ValueError("fact group requires a scope level")
        if self.value_template is not None and (
            not self.claim_key
            or not isinstance(self.value_template, str)
            or self.value_template.count("{value}") != 1
        ):
            raise ValueError("a claim value template must contain one {value} field")
        for value in (self.subject_id, self.predicate, self.claim_key):
            if not isinstance(value, str) or (value and not value.strip()):
                raise ValueError("invalid fact group identity")
        if self.claim_key:
            if self.subject_id or self.predicate or self.claim_key.startswith("atom:"):
                raise ValueError("ordinary claim group requires a non-reserved key")
        elif not (self.subject_id and self.predicate):
            raise ValueError("admitted fact group requires a subject and predicate")

    def correction_event_type(self, scope: MemoryScope) -> str:
        """Count corrections to this field without mixing unrelated fields."""
        if not self.claim_key or self.value_template is not None:
            raise ValueError("registered plain fact required")
        identity = (scope.project(self.scope_level).partition_key(), self.claim_key)
        return CORRECTION_PREFIX + sha256(canonical_json(identity).encode()).hexdigest()

    def key(self, scope: MemoryScope) -> str:
        return self.claim_key or fact_slot_key(
            scope.project(self.scope_level), self.subject_id, self.predicate
        )


def registered_questions(questions: Mapping[str, FactGroup] | None):
    routes = {}
    for alias, group in (questions or {}).items():
        if not isinstance(alias, str) or not alias.strip() or not isinstance(group, FactGroup):
            raise ValueError("invalid registered fact question")
        key = alias.strip()
        if key in routes:
            raise ValueError("duplicate registered fact question")
        routes[key] = group
    return MappingProxyType(routes)


def registered_event_fields(
    fields: Mapping[tuple[str, str], str] | None,
    questions: Mapping[str, FactGroup],
):
    """Freeze host-adjudicated canonical event identities to registered plain fields."""
    if fields is None:
        return MappingProxyType({})
    if not isinstance(fields, Mapping):
        raise ValueError("invalid registered event field")
    plain_keys = {
        group.claim_key for group in questions.values()
        if group.claim_key and group.value_template is None
    }
    bindings = {}
    used = set()
    for identity, key in fields.items():
        if (
            type(identity) is not tuple or len(identity) != 2
            or any(type(part) is not str or not part or part != part.strip()
                   or len(part) > 128 for part in identity)
            or type(key) is not str or key not in plain_keys
        ):
            raise ValueError("invalid registered event field")
        if key in used:
            raise ValueError("ambiguous registered event field")
        bindings[identity] = key
        used.add(key)
    return MappingProxyType(bindings)


def validate_fact_pair(scope, groups):
    """The first native pair port is restricted to two distinct local plain fields."""
    if (
        type(scope) is not MemoryScope
        or type(groups) is not tuple
        or len(groups) != 2
        or any(
            type(group) is not FactGroup
            or not group.claim_key
            or group.value_template is not None
            or scope.project(group.scope_level) != scope
            for group in groups
        )
        or groups[0].claim_key == groups[1].claim_key
    ):
        raise ValueError("two_distinct_local_plain_fact_groups_required")


class FactGroupOverflow(ValueError):
    """All members are required to determine the state of this group."""


@dataclass(frozen=True, slots=True)
class FactSnapshot:
    claims: tuple[Claim, ...]
    info: dict = field(default_factory=lambda: {"conflicts": [], "atom_support": {}})
    records_read: int = 0
    history_rows_read: int = 0
    partial_reason: str | None = None
    source_quote: dict | None = None
    registered_source: bool = False


class FactGroupReader(Protocol):
    async def save_fact_lookup_trace(self, trace): ...

    async def read_fact_group(
        self,
        scope: MemoryScope,
        group: FactGroup,
        *,
        valid_at: datetime,
        known_at: datetime,
    ) -> FactSnapshot: ...


def visible_partitions(scope):
    from itertools import product

    choices = [
        (None, value) if value is not None else (None,)
        for value in (scope.user_id, scope.agent_id, scope.workspace_id, scope.session_id)
    ]
    return [
        MemoryScope(scope.tenant_id, scope.namespace, *ids).partition_key()
        for ids in product(*choices)
    ]


def authorized_snapshot(group, claims, info, records, history_rows, live_ids, allowed_sources):
    visible = tuple(
        c
        for c in claims
        if c.id in live_ids
        and c.provenance.source_event_ids
        and set(c.provenance.source_event_ids) <= allowed_sources
    )
    # Ordinary keys are single-valued too. Overlapping published versions cannot
    # be resolved by the order of the packer.
    if group.claim_key and len(visible) > 1:
        info = {
            **info,
            "conflicts": [{"claim_key": group.claim_key, "claim_ids": [c.id for c in visible]}],
        }
        visible = ()
    return FactSnapshot(visible, info, records, history_rows)


def project_group(records, valid_at, known_at):
    from .atom_state import current_snapshot_versions, project_records, select_record_snapshots

    current = current_snapshot_versions(records, known_at)
    versions_read = sum(len(r["versions"]) for r in records if r["id"] not in current)
    claims, info = project_records(select_record_snapshots(records, known_at), valid_at)
    return claims, info, len(records), versions_read


@dataclass(frozen=True, slots=True)
class FactAnswer:
    """Structured answer for a single-valued registered property, with current citations."""

    status: str
    value: object
    citations: tuple[Citation, ...]
    reason: str

    @classmethod
    def from_bundle(cls, bundle: MemoryBundle):
        from .delivery_guard import require_validated_delivery

        require_validated_delivery(bundle)
        lookup = bundle.retrieval_metadata.get("fact_lookup")
        if not isinstance(lookup, Mapping):
            raise ValueError("registered fact result required")
        status, reason = lookup["status"], lookup["reason"]
        if status in {"unknown", "conflict", "context_required", "partial"}:
            return cls(status, None, (), reason)
        if status != "supported":
            raise ValueError("unrecognized fact status")
        if len(bundle.current_state) != 1:
            return cls("partial", None, (), "structured_assertion_not_delivered")
        claim = bundle.current_state[0]
        if lookup.get("representation") == "claim":
            quote = lookup.get("source_quote")
            if (
                not isinstance(quote, Mapping)
                or quote.get("value_binding")
                not in ("literal_value", "source_template", "json_field")
                or quote.get("text") != claim.text
                or quote.get("source_event_id") not in claim.provenance.source_event_ids
            ):
                return cls("partial", None, (), "source_value_unverified")
        proofs = tuple(
            c
            for c in bundle.citations
            if c.memory_id == claim.id and c.source_event_ids == claim.provenance.source_event_ids
        )
        if not proofs:
            return cls("partial", None, (), "citation_not_delivered")
        return cls(status, claim.value, proofs, reason)


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("ambiguous JSON field")
    return fields


def _reject_constant(value):
    raise ValueError("non-finite JSON number")


def _value_binding(group, claim):
    if group.value_template is not None:
        if isinstance(claim.value, str) and (
            group.value_template.replace("{value}", claim.value) == claim.text
        ):
            return "source_template"
        return None
    if isinstance(claim.value, str) and claim.value == claim.text:
        return "literal_value"
    if claim.text.lstrip().startswith("{"):
        try:
            fields = json.loads(
                claim.text, object_pairs_hook=_unique_fields, parse_constant=_reject_constant
            )
        except (ValueError, RecursionError):
            return None
        if group.claim_key in fields and (
            canonical_json(fields[group.claim_key]) == canonical_json(claim.value)
        ):
            return "json_field"
    return None


def _registered_source(group, claim, row):
    """Attest only the native registered write's exact field and original source.

    Literal value binding alone cannot establish that a generic event really
    describes the registered field. Keep this flag separate from source_quote:
    existing point lookups may legitimately use other kinds of observations.
    The database adapter supplies all columns from the same read snapshot.
    """
    if (
        group.value_template is not None
        or not group.claim_key
        or claim.key != group.claim_key
        or claim.provenance.extractor != "registered_fact"
        or claim.provenance.source_event_ids != (row["id"],)
        or row["partition_key"] != claim.scope.partition_key()
        or not row["whole_source"]
        or _value_binding(group, claim) != "literal_value"
    ):
        return False
    event_type = group.correction_event_type(claim.scope) if claim.corrects_id else FACT_EVENT
    if row["event_type"] != event_type:
        return False
    metadata = row["metadata_json"]
    try:
        if isinstance(metadata, str):
            metadata = json.loads(
                metadata, object_pairs_hook=_unique_fields, parse_constant=_reject_constant
            )
        if not isinstance(metadata, Mapping) or set(metadata) != {
            "claim_key", "valid_from", "corrects_id"
        }:
            return False
        start = datetime.fromisoformat(metadata["valid_from"])
        if (
            start.utcoffset() is None
            or start != claim.valid_from
            or metadata["claim_key"] != claim.key
            or metadata["corrects_id"] != claim.corrects_id
        ):
            return False
        payload = f"{event_type}:{claim.text}:{canonical_json(metadata)}"
        return sha256(payload.encode("utf-8")).hexdigest() == row["content_hash"]
    except (TypeError, ValueError, RecursionError, OverflowError):
        return False


def attach_source_quote(group, snapshot, row):
    from dataclasses import replace

    if row is None:
        return snapshot
    claim = snapshot.claims[0]
    start = row["position"] - 1
    return replace(
        snapshot,
        registered_source=_registered_source(group, claim, row),
        source_quote={
            "source_event_id": row["id"],
            "event_content_hash": row["content_hash"],
            "text": claim.text,
            "start": start,
            "end": start + len(claim.text),
            "unit": "characters",
            "value_binding": _value_binding(group, claim) if row["whole_source"] else None,
        },
    )
