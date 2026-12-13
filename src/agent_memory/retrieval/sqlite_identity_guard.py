"""Validate a reviewed identity and its sources at one SQLite read boundary.

Reserve native registry, ontology and memory writers without waiting.
Keep all reservations until identity and source checks have completed.
No database changes or external calls here.
This does not grant a durable right to perform a later external action.
"""

import json
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from ..domain import canonical_json
from ..ontology.model import OntologyEntityCandidates, _schema_payload
from ..ontology.registry import SQLiteOntologyRegistry
from ..ontology.schema import deserialize_ontology_schema, ontology_schema_digest
from ..ontology.store import SQLiteOntologyStore
from .evidence_research_contracts import digest


def read_candidates(store, scope, ontology, version, references, max_scan, *, repository=None):
    """All spellings and source bindings come from the same bounded scan."""
    with closing(store._connect()) as index:
        index.execute("BEGIN")
        candidates, binding, sources = _candidates(
            index, scope, ontology, version, references, max_scan,
        )
        if repository is not None:
            with closing(repository._connect()) as memory:
                binding = _bind_revisions(memory, repository, scope, sources, binding)
                if binding is None:
                    raise ValueError("identity_sources_unavailable")
        return candidates, binding


def _candidates(index, scope, ontology, version, references, max_scan):
    partition = scope.partition_key()
    epoch_row = index.execute(
        "SELECT epoch FROM ontology_identity_epochs WHERE partition_key = ? "
        "AND ontology_id = ? AND ontology_version = ?", (partition, ontology, version),
    ).fetchone()
    epoch = 0 if epoch_row is None else epoch_row[0]
    rows = index.execute(
        "SELECT entity_id, class_id, label, aliases_json, source_event_ids_json "
        "FROM ontology_entities WHERE partition_key = ? AND ontology_id = ? "
        "AND ontology_version = ? AND archived_at IS NULL ORDER BY entity_id LIMIT ?",
        (partition, ontology, version, max_scan + 1),
    ).fetchall()
    complete = len(rows) <= max_scan
    matches = {ref: [] for ref in references}
    bindings = []
    sources = set()
    if not complete:
        rows = ()  # Never use a truncated candidate set for a unique match.
    for entity_id, class_id, label, encoded, evidence in rows:
        aliases = json.loads(encoded)
        if type(aliases) is not list or any(type(v) is not str for v in aliases):
            raise ValueError("invalid_identity_aliases")
        found = [ref for ref in matches if ref == entity_id or ref == label or ref in aliases]
        if not found:
            continue
        for ref in found:
            matches[ref].append(entity_id)
        ids = json.loads(evidence)
        if type(ids) is not list or not ids or any(type(v) is not str or not v for v in ids):
            raise ValueError("invalid_identity_sources")
        bindings.append((entity_id, class_id, label, sorted(aliases), sorted(ids)))
        sources.update(ids)
    candidates = tuple(
        (ref, OntologyEntityCandidates(scope, ontology, version, tuple(sorted(ids)), complete))
        for ref, ids in matches.items()
    )
    return candidates, digest(("sqlite-identity/2", epoch, bindings)), sources


def _ordered_schema(payload):
    # The index preserves declaration order. Catalog serialization sorts
    # classes, parents and properties, and separately includes creation time.
    data = json.loads(payload)
    data["classes"].sort(key=lambda item: item["class_id"])
    for item in data["classes"]:
        item["parent_ids"].sort()
    data["properties"].sort(key=lambda item: item["property_id"])
    return canonical_json(data)


def _matches(snapshot, registry, index, memory, repository):
    partition = snapshot.query.scope.partition_key()
    activation = snapshot.activation
    row = registry.execute(
        "SELECT version, digest, generation FROM ontology_activation "
        "WHERE scope = ? AND ontology = ?",
        (partition, snapshot.ontology_id),
    ).fetchone()
    if row is None or tuple(row) != (activation.version, activation.digest, activation.generation):
        return False
    document = registry.execute(
        "SELECT document FROM ontology_catalog "
        "WHERE scope = ? AND ontology = ? AND version = ?",
        (partition, snapshot.ontology_id, activation.version),
    ).fetchone()
    indexed = index.execute(
        "SELECT schema_json FROM ontology_schemas WHERE ontology_id = ? AND version = ?",
        (snapshot.ontology_id, activation.version),
    ).fetchone()
    if document is None or indexed is None:
        return False
    schema = deserialize_ontology_schema(document[0])
    if (schema.ontology_id != snapshot.ontology_id or schema.version != activation.version
            or ontology_schema_digest(schema) != activation.digest
            or _ordered_schema(indexed[0]) != _schema_payload(schema)):
        return False

    row = index.execute(
        "SELECT index_id FROM ontology_index_identity WHERE singleton = 1"
    ).fetchone()
    if row is None or row[0] != snapshot.index_id:
        return False

    scope = snapshot.query.scope
    candidates, binding, sources = _candidates(
        index, scope, snapshot.ontology_id, activation.version,
        (ref for ref, _ in snapshot.candidates), snapshot.max_scan,
    )
    if (candidates != snapshot.candidates or not sources
            or not all(c.complete for _, c in candidates)):
        return False
    current = _bind_revisions(memory, repository, scope, sources, binding)
    return current is not None and current == snapshot.candidate_sources_sha256


def _bind_revisions(memory, repository, scope, sources, binding):
    # A stale projection may outlive the event that supported an alias.
    where, params = repository._visible_scope_clause(scope)
    versions = memory.execute(
        "SELECT id, content_hash, occurred_at FROM events "
        f"WHERE {where} AND archived_at IS NULL "
        "AND id IN (SELECT value FROM json_each(?)) ORDER BY id",
        (*params, json.dumps(sorted(sources))),
    ).fetchall()
    if len(versions) != len(sources):
        return None
    return digest(("sqlite-reviewed-sources/1", binding, tuple(tuple(row) for row in versions)))


@contextmanager
def reviewed_snapshot(repository, contract, reviewed, catalog, store):
    """Yield a guarded connection, or None if the prior review is no longer applicable."""
    from .identity_join import ReviewedDayJoin

    if (
        type(reviewed) is not ReviewedDayJoin
        or contract.fingerprint != reviewed.plan.contract.fingerprint
        or type(catalog) is not SQLiteOntologyRegistry
        or type(store) is not SQLiteOntologyStore
    ):
        yield None
        return

    with ExitStack() as stack:
        memory = stack.enter_context(closing(repository._connect()))
        memory.execute("PRAGMA busy_timeout = 0")
        memory_path = Path(memory.execute("PRAGMA database_list").fetchone()[2]).resolve(strict=True)
        registry_path = catalog._path.resolve(strict=True)
        index_path = store._database_path.resolve(strict=True)
        handles = {}
        for path in sorted({registry_path, index_path, memory_path}):
            # One handle when these tables share a file. Never create an
            # absent authority database or wait for a competing writer.
            if path == memory_path:
                connection = memory
            else:
                connection = stack.enter_context(closing(sqlite3.connect(
                    path.as_uri() + "?mode=rw", uri=True, timeout=0,
                )))
            connection.execute("BEGIN IMMEDIATE")
            handles[path] = connection

        if not _matches(
            reviewed.snapshot, handles[registry_path], handles[index_path], memory, repository,
        ):
            yield None
            return
        # The caller checks the memory sources here. Closing rolls back all
        # reservations on success, stale input, or any exception.
        yield memory
