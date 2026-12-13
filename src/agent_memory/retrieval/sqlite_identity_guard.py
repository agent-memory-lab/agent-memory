"""Validate a reviewed identity and its sources at one SQLite read boundary.

Only the native registry and ontology store participate. Reserve their writers
without waiting, compare the review, then keep both reservations until the
memory snapshot has been checked. No database changes or external calls here.
This does not grant a durable right to perform a later external action.
"""

import json
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from ..ontology.model import OntologyEntityCandidates
from ..ontology.registry import SQLiteOntologyRegistry
from ..ontology.store import SQLiteOntologyStore
from .evidence_research_contracts import digest


def read_candidates(store, scope, ontology, version, references, max_scan):
    """All spellings and source bindings come from the same bounded scan."""
    with closing(store._connect()) as index:
        candidates, binding, _ = _candidates(index, scope, ontology, version, references, max_scan)
        return candidates, binding


def _candidates(index, scope, ontology, version, references, max_scan):
    rows = index.execute(
        "SELECT entity_id, class_id, label, aliases_json, source_event_ids_json "
        "FROM ontology_entities WHERE partition_key = ? AND ontology_id = ? "
        "AND ontology_version = ? AND archived_at IS NULL ORDER BY entity_id LIMIT ?",
        (scope.partition_key(), ontology, version, max_scan + 1),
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
    return candidates, digest(bindings), sources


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
    if (candidates != snapshot.candidates or binding != snapshot.candidate_sources_sha256
            or not sources or not all(c.complete for _, c in candidates)):
        return False

    # A stale projection may outlive the event that supported an alias.
    where, params = repository._visible_scope_clause(scope)
    live = memory.execute(
        f"SELECT COUNT(*) FROM events WHERE {where} AND archived_at IS NULL "
        "AND id IN (SELECT value FROM json_each(?))",
        (*params, json.dumps(sorted(sources))),
    ).fetchone()[0]
    return live == len(sources)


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
        for path in sorted({registry_path, index_path}):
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

        if not memory.in_transaction:
            memory.execute("BEGIN")
        if not _matches(
            reviewed.snapshot, handles[registry_path], handles[index_path], memory, repository
        ):
            yield None
            return
        # The caller checks the memory sources here. Closing rolls back all
        # reservations on success, stale input, or any exception.
        yield memory
