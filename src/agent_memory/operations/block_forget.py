"""Exact block selectors before entering the ID-based native deletion cascade."""

from ..domain import ForgetMode, ForgetRequest, MemoryKind


def block_parameters(request: ForgetRequest) -> tuple[str, str, str, bool]:
    # Immutable target between preflight and mutation, including across awaits.
    ids = request.memory_ids
    if (request.all_in_scope is not False or type(ids) is not tuple or len(ids) != 1
            or type(ids[0]) is not str or not ids[0].strip()
            or not isinstance(request.mode, ForgetMode)):
        raise ValueError("block deletion requires one block ID and a valid mode")
    return request.scope.partition_key(), ids[0], MemoryKind.BLOCK.value, request.mode == ForgetMode.ERASE


def _lookup(*, postgres: bool) -> str:
    # The generic cascade selects across tables by ID. Never journal a target
    # that also identifies a different record in this exact partition.
    prefix, bind = ("agent_memory_", "%s") if postgres else ("", "?")
    conflicts = (
        ("events", "id"), ("claims", "id"), ("evolution_records", "id"), ("proposals", "id"),
        ("admission_records", "record_id"), ("admission_tombstones", "event_id"),
        ("derived_atom_headers", "identity"), ("memory_tombstones", "id"),
    )
    checks = "".join(
        f" AND NOT EXISTS (SELECT 1 FROM {prefix}{table} x"
        f" WHERE x.partition_key=b.partition_key AND x.{key}=b.id)"
        for table, key in conflicts
    )
    return (
        f"SELECT 1 FROM {prefix}artifacts b WHERE b.partition_key={bind} AND b.id={bind}"
        f" AND b.kind={bind} AND ({bind} OR (b.archived_at IS NULL AND b.status <> 'archived'))"
        + checks + (" FOR UPDATE OF b" if postgres else "")
    )


SQLITE_BLOCK_LOOKUP = _lookup(postgres=False)
POSTGRES_BLOCK_LOOKUP = _lookup(postgres=True)
