from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3
import time
from collections import deque
from collections.abc import Sequence
from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from itertools import batched, product
from pathlib import Path
from types import TracebackType
from typing import Any

from .consolidation.proposal_identity import validate_proposal_replay
from .domain import (
    ArtifactStatus,
    Claim,
    ClaimStatus,
    DecisionRecord,
    Episode,
    EvaluationRecord,
    FeedbackStatus,
    ForgetMode,
    ForgetRequest,
    ForgetResult,
    MemoryBlock,
    MemoryChannel,
    MemoryEvent,
    MemoryItem,
    MemoryKind,
    MemoryProposal,
    MemoryQuery,
    MemoryScope,
    OutcomeEvent,
    Procedure,
    ProposalResult,
    ProposalStatus,
    Provenance,
    RetrievalTrace,
    RewardSignal,
    ScopeLevel,
    StateDelta,
    canonical_json,
    utc_now,
)
from .operations import sqlite_retention
from .operations.artifact_dependencies import (
    ArtifactValidity,
    affected_memory_keys,
    dependency_ids,
)
from .operations.artifact_temporal import sqlite_current_claim_ids
from .operations.block_updates import resolve_block_dependencies
from .operations.sqlite_transaction import SQLiteTransactionWorker, transaction_methods
from .retrieval.analyzer import lexical_terms
from .retrieval.temporal_history import SQLiteClaimHistory, temporal_candidates


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _datetime(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _tokens(text: str) -> set[str]:
    return set(lexical_terms(text))


def _scope_values(scope: MemoryScope) -> tuple[str | None, ...]:
    return (
        scope.partition_key(),
        scope.tenant_id,
        scope.namespace,
        scope.user_id,
        scope.agent_id,
        scope.workspace_id,
        scope.session_id,
    )


def _provenance_json(provenance: Provenance) -> str:
    payload = asdict(provenance)
    payload["created_at"] = _iso(provenance.created_at)
    return canonical_json(payload)


def _provenance(value: str) -> Provenance:
    payload = json.loads(value)
    payload["source_event_ids"] = tuple(payload.get("source_event_ids", ()))
    payload["created_at"] = _datetime(payload.get("created_at")) or utc_now()
    return Provenance(**payload)


@transaction_methods
class SQLiteMemoryUnitOfWork:
    derived_coverage_contract = "write-hooks/1"
    refresh_scheduler_contract = "durable-coalescing/1"
    derived_parent_contract = "processing-graph/1"
    derived_page_contract = "page-full-rebuild/1"
    question_runtime_contract = "question-runtime/2"
    question_gc_contract = "question-reachability-gc/1"
    question_page_contract = "project-question-scenario/1"
    derived_qualified_contract = "qualified-current-route/1"

    def __init__(self, repository: SQLiteMemoryRepository, *, sync_lexical: bool = True) -> None:
        self._repository = repository
        self._sync_lexical = sync_lexical
        self._connection: sqlite3.Connection | None = None
        self._worker: SQLiteTransactionWorker | None = None
        self._state = "inactive"
        self._admission_batch_times: dict[tuple[str, str], str] = {}

    async def __aenter__(self) -> SQLiteMemoryUnitOfWork:
        if self._state != "inactive":
            raise RuntimeError("Unit of Work is already active")
        self._state = "entering"
        try:
            await self._repository._write_lock.acquire()
        except BaseException:
            self._state = "inactive"
            raise
        try:
            self._worker = SQLiteTransactionWorker()
            await self._worker.run(self._begin)
            self._state = "active"
            return self
        except BaseException:
            try:
                if self._worker is not None:
                    await self._worker.run(lambda: self._finish(commit=False))
            finally:
                await self._release()
            raise

    def _begin(self):
        self._connection = self._repository._connect()
        self._connection.execute("BEGIN IMMEDIATE")
        self._admission_batch_times = {}
        self._refresh_scheduler_namespace = None

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        worker = self._require_worker(allow_cancelled=True)
        self._state = "closing"
        cancelled = worker.cancelled.is_set()
        try:
            await worker.run(lambda: self._finish(commit=exc_type is None))
            if exc_type is None and cancelled:
                raise RuntimeError("Cancelled SQLite transaction cannot commit")
        finally:
            await self._release()

    def _finish(self, *, commit):
        connection = self._connection
        if connection is None:
            return
        try:
            if commit and not self._worker.cancelled.is_set():
                from .retrieval import sqlite_lexical_index

                if self._sync_lexical:
                    sqlite_lexical_index.synchronize(connection)
                # Cancellation before COMMIT poisons the whole transaction. Once
                # COMMIT has started, drain its outcome rather than racing rollback.
                if self._worker.cancelled.is_set():
                    connection.rollback()
                else:
                    connection.commit()
            else:
                connection.rollback()
        except BaseException:
            connection.rollback()
            raise
        finally:
            try:
                connection.close()
            finally:
                self._connection = None

    async def _release(self):
        try:
            if self._worker is not None:
                await self._worker.close()
        finally:
            self._worker = None
            self._state = "inactive"
            self._repository._write_lock.release()

    def _require_worker(self, *, allow_cancelled=False):
        if self._worker is None or self._state != "active":
            raise RuntimeError("Unit of Work is not active")
        if not allow_cancelled and self._worker.cancelled.is_set():
            raise RuntimeError("Cancelled SQLite transaction cannot continue")
        return self._worker

    async def run_sync(self, callback, /, *args, **kwargs):
        """Run callback(connection, ...) on this transaction's SQLite thread.

        Return materialized data. SQLite cursors/connections returned directly
        or inside lists/tuples/dicts become blocking compatibility handles.
        """
        worker = self._require_worker()
        nested = worker.owns_thread()

        def invoke():
            result = callback(self.connection, *args, **kwargs)
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()
                raise TypeError("run_sync requires a synchronous callback")
            return result if nested else worker.export(result)

        return await worker.run(invoke)

    @property
    def connection(self):
        """Synchronous compatibility access; use run_sync for async maintenance."""
        if self._connection is None or self._worker is None:
            raise RuntimeError("Unit of Work is not active")
        if self._worker.owns_thread():
            return self._connection
        self._require_worker()
        return self._worker.export(self._connection)

    async def find_event_by_idempotency(
        self, scope: MemoryScope, idempotency_key: str
    ) -> MemoryEvent | None:
        if self.connection.execute(
            "SELECT 1 FROM admission_tombstones WHERE partition_key = ? AND idempotency_key = ?",
            (scope.partition_key(), idempotency_key),
        ).fetchone():
            raise ValueError("event was forgotten and cannot be replayed")
        row = self.connection.execute(
            "SELECT * FROM events WHERE partition_key = ? AND idempotency_key = ?",
            (scope.partition_key(), idempotency_key),
        ).fetchone()
        return self._repository._event_from_row(row) if row else None

    async def claim_ids_for_event(self, event_id: str) -> Sequence[str]:
        rows = self.connection.execute(
            """SELECT s.claim_id FROM claim_sources s JOIN claims c ON c.id = s.claim_id
               WHERE s.event_id = ? AND c.archived_at IS NULL ORDER BY s.rowid""",
            (event_id,),
        ).fetchall()
        return tuple(row["claim_id"] for row in rows)

    async def events_exist(self, scope: MemoryScope, event_ids: Sequence[str]) -> bool:
        if not event_ids:
            return False
        where, params = self._repository._visible_scope_clause(scope)
        placeholders = ",".join("?" for _ in event_ids)
        row = self.connection.execute(
            f"""
            SELECT COUNT(DISTINCT id) AS count FROM events
            WHERE {where} AND archived_at IS NULL AND id IN ({placeholders})
            """,
            (*params, *event_ids),
        ).fetchone()
        return bool(row and row["count"] == len(set(event_ids)))

    async def find_proposal_result_for(self, proposal: MemoryProposal) -> ProposalResult | None:
        row = self.connection.execute(
            "SELECT * FROM proposals WHERE id = ?", (proposal.id,)
        ).fetchone()
        if row is None:
            return None
        validate_proposal_replay(
            proposal, self._repository._scope_from_row(row), json.loads(row["payload_json"]),
        )
        return await self.find_proposal_result(proposal.id)

    async def find_proposal_result(self, proposal_id: str) -> ProposalResult | None:
        row = self.connection.execute(
            "SELECT * FROM proposals WHERE id = ?", (proposal_id,)
        ).fetchone()
        if row is None:
            return None
        return ProposalResult(
            proposal_id=row["id"],
            status=ProposalStatus(row["status"]),
            claim_id=row["claim_id"],
            state_delta_id=row["state_delta_id"],
            superseded_claim_id=row["superseded_claim_id"],
            reason=row["reason"],
        )

    async def find_feedback_record(
        self, record_id: str, record_type: str
    ) -> dict[str, object] | None:
        self._expire_pending_feedback()
        row = self.connection.execute(
            "SELECT * FROM evolution_records WHERE id = ? AND record_type = ?",
            (record_id, record_type),
        ).fetchone()
        return self._repository._feedback_from_row(row) if row else None

    async def find_feedback_by_idempotency(
        self, scope: MemoryScope, record_type: str, idempotency_key: str
    ) -> dict[str, object] | None:
        self._expire_pending_feedback()
        row = self.connection.execute(
            """
            SELECT * FROM evolution_records
            WHERE partition_key = ? AND record_type = ? AND idempotency_key = ?
            """,
            (scope.partition_key(), record_type, idempotency_key),
        ).fetchone()
        return self._repository._feedback_from_row(row) if row else None

    async def activate_pending_children(
        self, scope: MemoryScope, parent_id: str
    ) -> Sequence[str]:
        rows = self.connection.execute(
            """
            SELECT id FROM evolution_records
            WHERE partition_key = ? AND parent_id = ? AND feedback_status = ?
              AND invalidated_at IS NULL
            """,
            (scope.partition_key(), parent_id, FeedbackStatus.PENDING),
        ).fetchall()
        self.connection.execute(
            """
            UPDATE evolution_records SET feedback_status = ?
            WHERE partition_key = ? AND parent_id = ? AND feedback_status = ?
              AND invalidated_at IS NULL
            """,
            (
                FeedbackStatus.ACCEPTED,
                scope.partition_key(),
                parent_id,
                FeedbackStatus.PENDING,
            ),
        )
        return tuple(row["id"] for row in rows)

    async def supersede_feedback(self, scope: MemoryScope, record_id: str) -> None:
        previous = self.connection.execute(
            "SELECT feedback_status, invalidated_at FROM evolution_records "
            "WHERE partition_key=? AND id=?", (scope.partition_key(), record_id),
        ).fetchone()
        if previous and (previous["feedback_status"] == FeedbackStatus.INVALIDATED
                         or previous["invalidated_at"] is not None):
            raise ValueError("corrected feedback is no longer valid")
        self.connection.execute(
            """
            UPDATE evolution_records SET feedback_status = ?
            WHERE partition_key = ? AND id = ? AND feedback_status != ?
            """,
            (
                FeedbackStatus.SUPERSEDED,
                scope.partition_key(),
                record_id,
                FeedbackStatus.INVALIDATED,
            ),
        )
        self._repository._invalidate_feedback(
            self.connection,
            scope.partition_key(),
            {record_id},
            erase=False,
        )
        self.connection.execute(
            """
            UPDATE evolution_records
            SET feedback_status = ?, invalidated_at = NULL
            WHERE partition_key = ? AND id = ?
            """,
            (FeedbackStatus.SUPERSEDED, scope.partition_key(), record_id),
        )

    async def pending_feedback_count(self, scope: MemoryScope) -> int:
        self._expire_pending_feedback()
        row = self.connection.execute(
            """
            SELECT COUNT(*) AS count FROM evolution_records
            WHERE partition_key = ? AND feedback_status = ?
            """,
            (scope.partition_key(), FeedbackStatus.PENDING),
        ).fetchone()
        return int(row["count"] if row else 0)

    def _expire_pending_feedback(self) -> None:
        self.connection.execute(
            """
            UPDATE evolution_records SET feedback_status = ?
            WHERE feedback_status = ? AND expires_at IS NOT NULL AND expires_at <= ?
            """,
            (FeedbackStatus.EXPIRED, FeedbackStatus.PENDING, _iso(utc_now())),
        )

    async def append_event(self, event: MemoryEvent) -> None:
        event = deepcopy(event)
        deleted = self.connection.execute(
            """SELECT 1 FROM admission_tombstones
               WHERE event_id = ? OR (partition_key = ? AND idempotency_key = ?)
               LIMIT 1""",
            (event.id, event.scope.partition_key(), event.idempotency_key),
        ).fetchone()
        if deleted:
            raise ValueError("event was forgotten and cannot be replayed")
        self.connection.execute(
            """
            INSERT INTO events (
                id, partition_key, tenant_id, namespace, user_id, agent_id,
                workspace_id, session_id, event_type, content, metadata_json,
                occurred_at, ingested_at, idempotency_key, actor, source_uri,
                sensitivity, retention_class, schema_version, content_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.id,
                *_scope_values(event.scope),
                event.event_type,
                event.content,
                canonical_json(event.metadata),
                _iso(event.occurred_at),
                _iso(event.ingested_at),
                event.idempotency_key,
                event.actor,
                event.source_uri,
                event.sensitivity,
                event.retention_class,
                event.schema_version,
                event.content_hash,
            ),
        )

    async def save_consolidation_intent(self, event, result):
        """Persist the scheduler handoff in the source/claim write transaction."""
        from .operations import sqlite_consolidation_outbox

        sqlite_consolidation_outbox.save(self.connection, event, result)

    model_budget_contract = "model-budget/1"

    async def model_budget_lock(self):
        # BEGIN IMMEDIATE already serializes this repository's monetary authority.
        return None

    async def model_budget_get(self, kind, key):
        from .operations import sqlite_model_budget as store
        return store.get(self.connection, kind, key)

    async def model_budget_put(self, kind, key, payload):
        from .operations import sqlite_model_budget as store
        return store.put(self.connection, kind, key, payload)

    async def model_budget_records(self, kind):
        from .operations import sqlite_model_budget as store
        return store.records(self.connection, kind)

    async def derived_get(self, scope, kind, identity):
        from .operations import sqlite_derived

        return sqlite_derived.get(self.connection, scope, kind, identity)

    async def derived_put(self, scope, kind, identity, payload):
        from agent_memory.operations.refresh_schedule_contract import KINDS, snapshot

        if kind in KINDS:
            payload = snapshot(payload)
            await self.refresh_scheduler_lock(scope)
        payload = deepcopy(payload)
        from .operations import sqlite_derived

        return sqlite_derived.put(self.connection, scope, kind, identity, payload)

    async def derived_records(self, scope, kind):
        from .operations import sqlite_derived

        return sqlite_derived.records(self.connection, scope, kind)

    async def verification_candidates(self, scope, *, after=None, limit=128):
        from .operations import sqlite_verification

        return tuple(
            self._repository._admission_from_row(row)
            for row in sqlite_verification.candidates(
                self.connection, scope, after=after, limit=limit
            )
        )

    async def verification_active(self, scope, *, limit=4096):
        from .operations import sqlite_verification

        return sqlite_verification.active(self.connection, scope, limit=limit)

    async def model_delivery_reservation_delete(self, scope, identity, token):
        await self.lock_admission_scope(scope)
        row = await self.derived_get(scope, "model_authorization", identity)
        if not row or not (
            row.get("schema") == "model-delivery-reservation/1"
            and row.get("state") == "reserved" and row.get("stage") == "delivery"
            and row.get("consumed") is False and row.get("token") == token
        ):
            return False
        self.connection.execute(
            "DELETE FROM derived_entries WHERE partition_key=? "
            "AND kind='model_authorization' AND identity=?",
            (scope.partition_key(), identity),
        )
        return True

    model_authorization_archive_contract = "model-authorization-archive/1"

    async def model_authorization_archive_delete(self, scope, kind, identity):
        await self.lock_admission_scope(scope)
        if kind not in {"model_authorization", "model_authorization_archive_pending"}:
            raise ValueError("unsupported model authorization archive kind")
        self.connection.execute(
            "DELETE FROM derived_entries WHERE partition_key=? AND kind=? AND identity=?",
            (scope.partition_key(), kind, identity),
        )

    async def derived_gc_snapshot(self, scope, *, max_records, max_edges, max_bytes):
        await self.refresh_scheduler_lock(scope)
        from .operations import sqlite_derived

        return sqlite_derived.gc_snapshot(
            self.connection, scope, max_records=max_records, max_edges=max_edges,
            max_bytes=max_bytes
        )

    async def derived_gc_delete(self, scope, kind, identity):
        await self.refresh_scheduler_lock(scope)
        from .operations import sqlite_derived

        return sqlite_derived.gc_delete(self.connection, scope, kind, identity)

    async def derived_header(self, scope, record_id):
        from .operations import sqlite_derived

        return sqlite_derived.get_header(self.connection, scope, record_id)

    async def derived_headers(self, scope):
        await self.lock_admission_scope(scope)
        from .operations import sqlite_derived

        return sqlite_derived.headers(self.connection, scope)

    async def derived_project_index(self, scope):
        await self.lock_admission_scope(scope)
        from .operations import sqlite_project_index as project_index

        old = await self.derived_get(scope, "project_index", "scope")
        row = project_index.ensure(self.connection, scope)
        if old is None or old.get("generation") != row["generation"]:
            from agent_memory.derived import subscriptions

            gate = await self.derived_get(scope, "subscription_index", "scope")
            if gate is not None:
                gate["state"] = "needs_backfill"
                await self.derived_put(scope, "subscription_index", "scope", gate)
            await subscriptions.ensure_index(self, scope)
        return row

    async def derived_project_candidates(self, scope, contract_fingerprint, project_id):
        await self.derived_project_index(scope)
        from .operations import sqlite_project_index as project_index

        return project_index.candidates(
            self.connection, scope, contract_fingerprint, project_id
        )

    async def derived_project_source_proof(self, scope, source_id):
        await self.lock_admission_scope(scope)
        from .operations import sqlite_project_index as project_index

        return project_index.source_metadata(self.connection, scope, source_id)

    async def derived_project_source_proofs(self, scope, source_ids):
        await self.lock_admission_scope(scope)
        from .operations import sqlite_project_index as project_index

        return project_index.source_metadata_many(self.connection, scope, source_ids)

    async def derived_candidates(self, scope, slots):
        from .operations import sqlite_derived

        return sqlite_derived.candidates(self.connection, scope, slots)

    async def derived_edges(self, scope, revision_id, values):
        values = deepcopy(tuple(values))
        from .operations import sqlite_derived

        return sqlite_derived.edges(self.connection, scope, revision_id, values)

    async def derived_reverse(self, scope, parent):
        from .operations import sqlite_derived

        return sqlite_derived.reverse(self.connection, scope, parent)

    async def retention_head_get(self, scope, kind, identity):
        return sqlite_retention.head_get(self.connection, scope, kind, identity)

    async def retention_head_put(self, scope, kind, identity, payload, expected_generation):
        payload = deepcopy(payload)
        await self.lock_admission_scope(scope)
        result = sqlite_retention.head_put(
            self.connection, scope, kind, identity, payload, expected_generation
        )
        if kind == "interpretation":
            from agent_memory.derived.service import interpretation_changed

            batch_at = self._admission_batch_times.get((scope.tenant_id, scope.namespace))
            await interpretation_changed(
                self, scope, identity,
                at=max(utc_now(), datetime.fromisoformat(batch_at)) if batch_at else utc_now(),
            )
        elif kind == "document":
            from .derived.service import document_changed

            await document_changed(self, scope, at=utc_now())
        return result

    async def get_source_event(self, scope, event_id):
        row = self.connection.execute(
            "SELECT * FROM events WHERE partition_key=? AND id=? AND archived_at IS NULL",
            (scope.partition_key(), event_id),
        ).fetchone()
        return self._repository._event_from_row(row) if row else None

    async def retention_update(self, scope, request_id, payload):
        return sqlite_retention.update(self.connection, scope, request_id, payload)

    async def retention_active(self, scope):
        return sqlite_retention.active(self.connection, scope)

    async def delivery_get(self, scope, kind, identity):
        from .operations import sqlite_delivery

        return sqlite_delivery.get(self.connection, scope, kind, identity)

    async def delivery_insert(self, scope, kind, identity, payload):
        from .operations import sqlite_delivery

        return sqlite_delivery.insert(self.connection, scope, kind, identity, payload)

    async def delivery_count(self, scope, kind):
        from .operations import sqlite_delivery

        return sqlite_delivery.count(self.connection, scope, kind)

    async def refresh_scheduler_lock(self, scope):
        namespace = (scope.tenant_id, scope.namespace)
        previous = getattr(self, "_refresh_scheduler_namespace", None)
        if previous is not None and previous != namespace:
            raise ValueError("scheduler transaction cannot acquire a second namespace")
        await self.lock_admission_scope(scope)
        self._refresh_scheduler_namespace = namespace

    async def refresh_scheduler_observe_clock(self, scope, *, now):
        from .operations import sqlite_refresh_schedule as schedule

        await self.refresh_scheduler_lock(scope)
        return schedule.observe_clock(self.connection, now=now)

    async def refresh_scheduler_clock(self, scope):
        from .operations import sqlite_refresh_schedule as schedule

        await self.refresh_scheduler_lock(scope)
        return schedule.clock(self.connection)

    async def purge_restore_clock(self, scopes):
        """Read the singleton floor after restore verification prelocks all scopes.

        Keep ordinary scheduler operations restricted to one namespace. Recovery
        only reads this clock and already holds the native SQLite write lock.
        """
        from .operations import sqlite_refresh_schedule as schedule

        return schedule.clock(self.connection)

    async def refresh_scheduler_config(self, limits):
        from .operations import sqlite_refresh_schedule as schedule

        if getattr(self, "_refresh_scheduler_namespace", None) is None:
            raise ValueError("scheduler scope lock required before configuration")
        return schedule.config(self.connection, limits)

    async def refresh_scheduler_due(self, *, now, adapter_keys, limit=128):
        from .operations import sqlite_refresh_schedule as schedule

        return schedule.due(
            self.connection, now=now, adapter_keys=adapter_keys, limit=limit
        )

    async def refresh_scheduler_expired(self, *, now, adapter_keys, limit=128):
        from .operations import sqlite_refresh_schedule as schedule

        return schedule.due(
            self.connection, now=now, adapter_keys=adapter_keys, limit=limit, expired=True
        )

    async def refresh_scheduler_usage(self, *, now, tenant_id, instance_key):
        from .operations import sqlite_refresh_schedule as schedule

        return schedule.usage(
            self.connection, now=now, tenant_id=tenant_id, instance_key=instance_key
        )

    async def refresh_scheduler_reserve(
        self, scope, execution_id, *, instance_key, units=1, limits
    ):
        from agent_memory.operations.refresh_schedule_contract import snapshot

        limits = snapshot(limits)
        from .operations import sqlite_refresh_schedule as schedule

        await self.refresh_scheduler_lock(scope)
        return schedule.reserve(
            self.connection, scope, execution_id, instance_key=instance_key,
            units=units, limits=limits,
        )

    async def refresh_scheduler_release(self, scope, execution_id):
        from .operations import sqlite_refresh_schedule as schedule

        await self.refresh_scheduler_lock(scope)
        return schedule.release(self.connection, scope, execution_id)

    async def refresh_scheduler_turn(self, scope):
        from .operations import sqlite_refresh_schedule as schedule

        await self.refresh_scheduler_lock(scope)
        return schedule.turn(self.connection, scope)

    async def refresh_get(self, scope, kind, identity):
        from .operations import sqlite_refresh

        return sqlite_refresh.get(self.connection, scope, kind, identity)

    async def refresh_put(self, scope, kind, identity, payload):
        from .operations import sqlite_refresh

        return sqlite_refresh.put(self.connection, scope, kind, identity, payload)

    async def refresh_records(self, scope, kind):
        from .operations import sqlite_refresh

        return sqlite_refresh.records(self.connection, scope, kind)

    async def index_recovery_get(self, scope, channel, epoch, kind, identity):
        from .operations import sqlite_index

        return sqlite_index.recovery_get(self.connection, scope, channel, epoch, kind, identity)

    async def index_recovery_put(self, scope, channel, epoch, kind, identity, payload):
        from .operations import sqlite_index

        return sqlite_index.recovery_put(
            self.connection, scope, channel, epoch, kind, identity, payload
        )

    async def index_recovery_count(self, scope, channel, epoch, kind):
        from .operations import sqlite_index

        return sqlite_index.recovery_count(self.connection, scope, channel, epoch, kind)

    async def retention_requests(self, scope):
        return sqlite_retention.requests(self.connection, scope)

    async def index_job_position(self, scope, channel, epoch, publication_id):
        from .operations import sqlite_index

        return sqlite_index.position(self.connection, scope, channel, epoch, publication_id)

    async def index_job_get(self, scope, channel, epoch, token_id):
        from .operations import sqlite_index
        return sqlite_index.job_get(self.connection, scope, channel, epoch, token_id)

    async def index_job_put(self, scope, row):
        from .operations import sqlite_index
        return sqlite_index.job_put(self.connection, scope, row)

    async def index_jobs(self, scope, channel, epoch):
        from .operations import sqlite_index
        return sqlite_index.jobs(self.connection, scope, channel, epoch)

    async def index_document_get(self, scope, channel, candidate_id):
        from .operations import sqlite_index
        return sqlite_index.document_get(self.connection, scope, channel, candidate_id)

    async def index_document_put(self, scope, channel, candidate_id, document):
        from .operations import sqlite_index
        return sqlite_index.document_put(self.connection, scope, channel, candidate_id, document)

    async def index_lookup(self, scope, channel, slot_key, limit):
        from .operations import sqlite_index
        return sqlite_index.lookup(self.connection, scope, channel, slot_key, limit)

    async def forget_for_restore(self, request):
        return self._repository._forget_on_connection(
            self.connection, request, replay=True
        )

    async def purge_import(self, scope, entry):
        from .operations import sqlite_purge

        return sqlite_purge.import_entry(self.connection, scope, entry)

    async def purge_restore_get(self, scope, identity):
        from .operations import sqlite_purge

        return sqlite_purge.restore_get(self.connection, scope, identity)

    async def purge_restore_put(self, scope, identity, payload):
        from .operations import sqlite_purge

        return sqlite_purge.restore_put(self.connection, scope, identity, payload)

    async def purge_restore_count(self, scope):
        from .operations import sqlite_purge

        return sqlite_purge.restore_count(self.connection, scope)

    async def purge_head(self, scope):
        from .operations import sqlite_purge

        return sqlite_purge.head(self.connection, scope)

    async def purge_page(self, scope, after, limit):
        from .operations import sqlite_purge

        return sqlite_purge.page(self.connection, scope, after, limit)

    async def purge_journal_revision(self, scope):
        row = self.connection.execute(
            "SELECT revision FROM retention_purge_revisions WHERE partition_key=?",
            (scope.partition_key(),),
        ).fetchone()
        return row[0] if row else None

    async def source_erased(self, scope, identity):
        from .operations import sqlite_purge

        return sqlite_purge.erased(self.connection, scope, identity)

    async def producer_get(self, scope, producer_id):
        return sqlite_retention.producer_get(self.connection, scope, producer_id)

    async def producer_put(self, scope, producer_id, payload):
        return sqlite_retention.producer_put(self.connection, scope, producer_id, payload)

    async def retention_epoch(self, scope):
        return sqlite_retention.epoch(self.connection, scope)

    async def retention_get(self, scope, kind, request_id):
        return sqlite_retention.get(self.connection, scope, kind, request_id)

    async def retention_insert(self, scope, kind, request_id, payload):
        sqlite_retention.insert(self.connection, scope, kind, request_id, payload)

    async def retention_count(self, scope, kind):
        return sqlite_retention.count(self.connection, scope, kind)

    async def retention_identity_owner(self, scope, event_id, idempotency_key):
        return sqlite_retention.identity_owner(self.connection, scope, event_id, idempotency_key)

    async def lock_admission_scope(self, scope: MemoryScope) -> None:
        # BEGIN IMMEDIATE already serializes publication and deletion across connections.
        _ = self.connection

    async def get_admission_record(
        self, scope: MemoryScope, record_id: str
    ) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT * FROM admission_records WHERE partition_key = ? AND record_id = ?",
            (scope.partition_key(), record_id),
        ).fetchone()
        return self._repository._admission_from_row(row) if row else None

    async def list_admission_records(
        self, scope: MemoryScope, slot_key: str | None = None
    ) -> tuple[dict[str, Any], ...]:
        return self._repository._read_admission_records(
            self.connection, scope, slot_key=slot_key, exact=True
        )

    async def list_admission_barriers(self, scope: MemoryScope, slot_key: str):
        rows = self._repository._read_admission_records(
            self.connection, scope, slot_key=slot_key, exact=True, barriers=True
        )
        return tuple(r for r in rows if "contribution_barrier" in r["payload"])

    async def get_admission_record_at(self, scope, record_id, known_at, *, metadata_only=False):
        from .operations.sqlite_project_history import record_at

        return record_at(self.connection, scope, record_id, known_at, metadata_only=metadata_only)

    async def get_source_revision_metadata(self, scope, event_id):
        from .operations.sqlite_project_history import source_revision_metadata

        return source_revision_metadata(self.connection, scope, event_id)

    async def save_admission_record(
        self,
        scope: MemoryScope,
        record_id: str,
        event_id: str,
        slot_key: str,
        payload: dict[str, Any],
        expected_version: int,
    ) -> int:
        payload = deepcopy(payload)
        await self.derived_project_index(scope)
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer")
        if not record_id or not event_id or not slot_key or not isinstance(payload, dict):
            raise ValueError("admission identity and dictionary payload are required")
        if payload.get("deleted"):
            raise ValueError("admission tombstones are reserved for deletion")
        claim_id = payload.get("claim_id")
        if claim_id is not None:
            claim = self.connection.execute(
                "SELECT 1 FROM claims WHERE id = ? AND partition_key = ? AND archived_at IS NULL",
                (claim_id, scope.partition_key()),
            ).fetchone()
            if claim is None:
                raise ValueError("published admission claim is missing or outside the scope")
        event_ids = self._repository._admission_source_ids(payload) | {event_id}
        for source_id in event_ids:
            event = self.connection.execute(
                "SELECT * FROM events WHERE id = ? AND archived_at IS NULL", (source_id,)
            ).fetchone()
            if event is None:
                raise ValueError("admission source is missing or archived")
            source_scope = self._repository._scope_from_row(event)
            allowed = {source_scope}
            for level in ScopeLevel:
                try:
                    allowed.add(source_scope.project(level))
                except ValueError:
                    continue
            if scope not in allowed:
                raise ValueError("admission source cannot publish into this scope")
            if self.connection.execute(
                "SELECT 1 FROM admission_tombstones WHERE event_id = ? LIMIT 1",
                (source_id,),
            ).fetchone():
                raise ValueError("admission source was forgotten")
        existing = self.connection.execute(
            "SELECT * FROM admission_records WHERE record_id = ?", (record_id,)
        ).fetchone()
        if existing is not None:
            if (
                existing["partition_key"] != scope.partition_key()
                or existing["event_id"] != event_id
                or existing["slot_key"] != slot_key
                or existing["version"] != expected_version
                or json.loads(existing["payload_json"]).get("deleted")
            ):
                raise ValueError("admission update conflict or deleted record")
        elif expected_version != 0:
            raise ValueError("admission update conflict")
        version = expected_version + 1
        namespace = (scope.tenant_id, scope.namespace)
        if namespace not in self._admission_batch_times:
            self._admission_batch_times[namespace] = self._repository._admission_publication_time(
                self.connection, scope
            )
        recorded_at = self._admission_batch_times[namespace]
        if existing is not None and recorded_at < existing["recorded_at"]:
            raise ValueError("admission publication time precedes an existing version")
        payload_json = canonical_json(payload)
        if existing is None:
            self.connection.execute(
                """INSERT INTO admission_records
                   (record_id, partition_key, event_id, slot_key, scope_json,
                    payload_json, version, recorded_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (record_id, scope.partition_key(), event_id, slot_key,
                 canonical_json(asdict(scope)), payload_json, version, recorded_at),
            )
        else:
            changed = self.connection.execute(
                """UPDATE admission_records SET payload_json = ?, version = ?, recorded_at = ?
                   WHERE record_id = ? AND partition_key = ? AND version = ?""",
                (payload_json, version, recorded_at, record_id,
                 scope.partition_key(), expected_version),
            ).rowcount
            if changed != 1:
                raise ValueError("admission update conflict")
        self.connection.execute(
            """INSERT INTO admission_versions
               (record_id, version, partition_key, payload_json, recorded_at)
               VALUES (?, ?, ?, ?, ?)""",
            (record_id, version, scope.partition_key(), payload_json, recorded_at),
        )
        from .derived.service import mark_slot_changed
        from .operations import sqlite_derived

        old_header = sqlite_derived.get_header(self.connection, scope, record_id)
        sqlite_derived.header(
            self.connection, scope, record_id, event_id, slot_key,
            json.loads(payload_json), version,
        )
        await mark_slot_changed(
            self, scope, slot_key, at=datetime.fromisoformat(recorded_at),
            old_header=old_header,
            new_header=sqlite_derived.get_header(self.connection, scope, record_id),
        )
        return version

    async def find_current_claim(self, scope: MemoryScope, key: str) -> Claim | None:
        row = self.connection.execute(
            """
            SELECT * FROM claims
            WHERE partition_key = ? AND claim_key = ? AND status = ? AND archived_at IS NULL
            ORDER BY version DESC LIMIT 1
            """,
            (scope.partition_key(), key, ClaimStatus.ACTIVE),
        ).fetchone()
        return self._repository._claim_from_row(row) if row else None

    async def claim_is_effective(self, claim: Claim, valid_at: datetime) -> bool:
        # A projected user/workspace claim can depend on session-scoped
        # evidence. Include those owners when checking protected lineage.
        rows = self.connection.execute(
            "SELECT DISTINCT tenant_id, namespace, user_id, agent_id, workspace_id, session_id "
            "FROM events WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(claim.provenance.source_event_ids),),
        ).fetchall()
        scopes = {claim.scope, *(self._repository._scope_from_row(row) for row in rows)}
        protected = set()
        for scope in scopes:
            protected.update(self._repository._admission_protected_sources(self.connection, scope))
        claims = SQLiteClaimHistory(self._repository).read(
            self.connection, claim.scope, valid_at, utc_now(), legacy_only=True,
            protected_sources=protected, claim_ids=(claim.id,), limit=1,
        )
        return any(current.id == claim.id for current in claims)

    async def save_claim(self, claim: Claim) -> None:
        self._repository._insert_claim(self.connection, claim)

    async def replace_current_claim(self, previous: Claim, current: Claim) -> None:
        cursor = self.connection.execute(
            """
            UPDATE claims SET status = ?, valid_to = ?, superseded_by = ?
            WHERE id = ? AND status = ? AND version = ?
            """,
            (
                ClaimStatus.SUPERSEDED,
                (
                    _iso(current.valid_from)
                    if current.valid_from > previous.valid_from
                    else (_iso(previous.valid_to) if previous.valid_to else None)
                ),
                current.id,
                previous.id,
                ClaimStatus.ACTIVE,
                previous.version,
            ),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("claim update conflict")
        self._repository._insert_claim(self.connection, current)

    async def add_claim_source(self, claim_id: str, event_id: str) -> None:
        row = self.connection.execute(
            "SELECT provenance_json FROM claims WHERE id = ?", (claim_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"claim not found: {claim_id}")
        provenance = _provenance(row["provenance_json"])
        if event_id in provenance.source_event_ids:
            return
        updated = Provenance(
            source_event_ids=(*provenance.source_event_ids, event_id),
            extractor=provenance.extractor,
            provider=provenance.provider,
            model=provenance.model,
            prompt_version=provenance.prompt_version,
            source_uri=provenance.source_uri,
            created_at=provenance.created_at,
        )
        self.connection.execute(
            "UPDATE claims SET provenance_json = ? WHERE id = ?",
            (_provenance_json(updated), claim_id),
        )
        self.connection.execute(
            "INSERT OR IGNORE INTO claim_sources (claim_id, event_id) VALUES (?, ?)",
            (claim_id, event_id),
        )

        SQLiteClaimHistory(self._repository).refresh_evidence(self.connection, claim_id)

    async def save_state_delta(self, delta: StateDelta) -> None:
        self.connection.execute(
            """
            INSERT INTO state_deltas (
                id, partition_key, tenant_id, namespace, user_id, agent_id,
                workspace_id, session_id, claim_key, operation, source_event_id,
                current_claim_id, previous_claim_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                delta.id,
                *_scope_values(delta.scope),
                delta.key,
                delta.operation,
                delta.source_event_id,
                delta.current_claim_id,
                delta.previous_claim_id,
                _iso(delta.created_at),
            ),
        )

    async def save_episode(self, episode: Episode) -> None:
        self._repository._validate_artifact_write(self.connection, episode)
        text = "\n".join(
            (
                f"Observation: {episode.observation}",
                f"Action: {episode.action}",
                f"Outcome: {episode.outcome}",
                f"Lesson: {episode.lesson}",
            )
        )
        self._repository._insert_artifact(
            self.connection,
            episode.id,
            episode.scope,
            MemoryKind.EPISODE,
            text,
            asdict(episode),
            episode.status,
            episode.version,
            episode.quality,
            episode.provenance,
            episode.occurred_at,
        )

    async def save_procedure(self, procedure: Procedure) -> None:
        self._repository._validate_artifact_write(self.connection, procedure)
        text = "\n".join((procedure.name, procedure.trigger, *procedure.steps))
        self._repository._insert_artifact(
            self.connection,
            procedure.id,
            procedure.scope,
            MemoryKind.PROCEDURE,
            text,
            asdict(procedure),
            procedure.status,
            procedure.version,
            1.0 if procedure.status == ArtifactStatus.ACTIVE else 0.5,
            procedure.provenance,
            procedure.created_at,
        )

    async def save_block(self, block: MemoryBlock, expected_version: int) -> MemoryBlock:
        row = self.connection.execute(
            "SELECT * FROM artifacts WHERE id = ?", (block.id,)
        ).fetchone()
        now = utc_now()
        if row is None:
            if expected_version != 0:
                raise RuntimeError(
                    f"memory block version conflict: expected {expected_version}, current 0"
                )
            block = resolve_block_dependencies(block, None)
            self._repository._validate_artifact_write(self.connection, block)
            stored = replace(block, version=1, created_at=now, updated_at=now)
            self._repository._insert_artifact(
                self.connection,
                stored.id,
                stored.scope,
                MemoryKind.BLOCK,
                f"{stored.title}\n{stored.content}",
                asdict(stored),
                stored.status,
                stored.version,
                1.0,
                stored.provenance,
                stored.updated_at,
            )
            return stored

        if (
            row["kind"] != MemoryKind.BLOCK
            or row["partition_key"] != block.scope.partition_key()
            or row["archived_at"] is not None
        ):
            raise RuntimeError("memory block id conflicts with an existing memory artifact")
        current = self._repository._block_from_row(row)
        if current.version != expected_version:
            raise RuntimeError(
                f"memory block version conflict: expected {expected_version}, "
                f"current {current.version}"
            )
        block = resolve_block_dependencies(block, current)
        self._repository._validate_artifact_write(self.connection, block)
        stored = replace(
            block,
            version=current.version + 1,
            created_at=current.created_at,
            updated_at=now,
        )
        cursor = self.connection.execute(
            """
            UPDATE artifacts
            SET text = ?, payload_json = ?, status = ?, version = ?, quality = ?,
                provenance_json = ?, occurred_at = ?
            WHERE id = ? AND partition_key = ? AND kind = ? AND version = ?
              AND archived_at IS NULL
            """,
            (
                f"{stored.title}\n{stored.content}",
                canonical_json(asdict(stored)),
                stored.status,
                stored.version,
                1.0,
                _provenance_json(stored.provenance),
                _iso(stored.updated_at),
                stored.id,
                stored.scope.partition_key(),
                MemoryKind.BLOCK,
                expected_version,
            ),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("memory block update conflict")
        return stored

    async def save_decision(self, decision: DecisionRecord) -> None:
        self._repository._insert_evolution_record(
            self.connection,
            decision.id,
            decision.scope,
            "decision",
            asdict(decision),
            decision.created_at,
        )

    async def policy_references_available(self, scope, identities):
        from .operations.artifact_dependencies import policy_references_available

        if not identities:
            return True
        if len(identities) > 128:
            return False
        rows = self._repository._artifact_dependency_rows(
            self.connection, scope, set(identities), tombstones=True, metadata_only=True
        )
        validity = self._repository._artifact_validity(self.connection, scope, rows)
        return policy_references_available(scope, identities, rows, validity)

    async def save_outcome(self, outcome: OutcomeEvent) -> None:
        self._repository._insert_evolution_record(
            self.connection,
            outcome.id,
            outcome.scope,
            "outcome",
            asdict(outcome),
            outcome.occurred_at,
        )

    async def save_evaluation(self, evaluation: EvaluationRecord) -> None:
        self._repository._insert_evolution_record(
            self.connection,
            evaluation.id,
            evaluation.scope,
            "evaluation",
            asdict(evaluation),
            evaluation.created_at,
        )

    async def save_reward(self, reward: RewardSignal) -> None:
        self._repository._insert_evolution_record(
            self.connection, reward.id, reward.scope, "reward", asdict(reward), reward.created_at
        )

    async def save_retrieval_trace(self, trace: RetrievalTrace) -> None:
        self._repository._insert_evolution_record(
            self.connection,
            trace.id,
            trace.scope,
            "retrieval",
            asdict(trace),
            trace.created_at,
        )

    async def save_proposal(self, proposal: MemoryProposal, result: ProposalResult) -> None:
        self.connection.execute(
            """
            INSERT INTO proposals (
                id, partition_key, tenant_id, namespace, user_id, agent_id,
                workspace_id, session_id, payload_json, status, claim_id,
                state_delta_id, superseded_claim_id, reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                proposal.id,
                *_scope_values(proposal.scope),
                canonical_json(asdict(proposal)),
                result.status,
                result.claim_id,
                result.state_delta_id,
                result.superseded_claim_id,
                result.reason,
                _iso(proposal.created_at),
            ),
        )


class SQLiteMemoryRepository:
    def __init__(self, database_path: str | Path, *, enable_query_facets: bool = False) -> None:
        if type(enable_query_facets) is not bool:
            raise TypeError("enable_query_facets must be a bool")
        self._path = str(database_path)
        if self._path in ("", ":memory:"):
            raise ValueError("SQLiteMemoryRepository requires a persistent file-backed database")
        self._enable_query_facets = enable_query_facets
        self._write_lock = asyncio.Lock()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self._path, timeout=30, uri=self._path.startswith("file:")
        )
        # Explicit URI parsing must not depend on SQLite's compile-time defaults.
        # Let SQLite resolve paths rather than duplicating its URI parser.
        # A connection-local database disappears when our per-operation connection closes.
        if self._path.startswith("file:"):
            try:
                if not connection.execute("PRAGMA database_list").fetchone()[2]:
                    raise ValueError(
                        "SQLiteMemoryRepository requires a persistent file-backed database"
                    )
            except BaseException:
                connection.close()
                raise
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
                if connection.in_transaction and connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='lexical_dirty'"
                ).fetchone():
                    from .retrieval import sqlite_lexical_index

                    sqlite_lexical_index.synchronize(connection)
        finally:
            connection.close()

    async def initialize(self) -> None:
        await asyncio.to_thread(self._initialize_sync)

    def _initialize_sync(self) -> None:
        self._enable_wal()
        with self._connection() as connection:
            # Keep every DDL script and migration behind the same database writer
            # lock. Legacy executescript() would commit and release it early.
            connection.execute("BEGIN IMMEDIATE")
            connection.autocommit = False
            connection.executescript(sqlite_retention.SCHEMA)
            from .operations import sqlite_model_budget

            connection.executescript(sqlite_model_budget.SCHEMA)
            from .operations import sqlite_derived

            connection.executescript(sqlite_derived.SCHEMA)
            from .operations import sqlite_project_index

            connection.executescript(sqlite_project_index.SCHEMA)
            from .operations import sqlite_refresh_schedule

            sqlite_refresh_schedule.initialize(connection)
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS memory_schema (
                    schema_version INTEGER PRIMARY KEY,
                    installed_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY,
                    partition_key TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    user_id TEXT,
                    agent_id TEXT,
                    workspace_id TEXT,
                    session_id TEXT,
                    event_type TEXT NOT NULL,
                    content TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    ingested_at TEXT NOT NULL,
                    idempotency_key TEXT,
                    actor TEXT NOT NULL,
                    source_uri TEXT,
                    sensitivity TEXT NOT NULL,
                    retention_class TEXT NOT NULL,
                    schema_version INTEGER NOT NULL,
                    content_hash TEXT NOT NULL,
                    archived_at TEXT
                );

                CREATE UNIQUE INDEX IF NOT EXISTS events_idempotency_idx
                ON events(partition_key, idempotency_key)
                WHERE idempotency_key IS NOT NULL;

                CREATE INDEX IF NOT EXISTS events_scope_idx
                ON events(tenant_id, namespace, user_id, agent_id, workspace_id, session_id);

                CREATE INDEX IF NOT EXISTS events_recent_scope_idx
                ON events(partition_key, occurred_at DESC, id DESC)
                WHERE archived_at IS NULL;

                CREATE TABLE IF NOT EXISTS claims (
                    id TEXT PRIMARY KEY,
                    partition_key TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    user_id TEXT,
                    agent_id TEXT,
                    workspace_id TEXT,
                    session_id TEXT,
                    claim_key TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    text TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    importance REAL NOT NULL,
                    status TEXT NOT NULL,
                    provenance_json TEXT NOT NULL,
                    valid_from TEXT NOT NULL,
                    valid_to TEXT,
                    created_at TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    supersedes TEXT,
                    superseded_by TEXT,
                    archived_at TEXT
                );

                CREATE TABLE IF NOT EXISTS claim_sources (
                    claim_id TEXT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
                    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
                    PRIMARY KEY (claim_id, event_id)
                );

                CREATE INDEX IF NOT EXISTS claim_sources_event_idx
                ON claim_sources(event_id);

                CREATE TABLE IF NOT EXISTS admission_records (
                    record_id TEXT PRIMARY KEY,
                    partition_key TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    slot_key TEXT NOT NULL,
                    scope_json TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version > 0),
                    recorded_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS admission_records_scope_slot_idx
                ON admission_records(partition_key, slot_key, record_id);
                CREATE INDEX IF NOT EXISTS admission_records_event_idx
                ON admission_records(event_id);
                CREATE TABLE IF NOT EXISTS admission_versions (
                    record_id TEXT NOT NULL
                        REFERENCES admission_records(record_id) ON DELETE CASCADE,
                    version INTEGER NOT NULL,
                    partition_key TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    PRIMARY KEY(record_id, version)
                );
                CREATE TABLE IF NOT EXISTS admission_tombstones (
                    partition_key TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    idempotency_key TEXT,
                    PRIMARY KEY(partition_key, event_id)
                );
                CREATE INDEX IF NOT EXISTS admission_tombstones_event_idx
                ON admission_tombstones(event_id);
                CREATE INDEX IF NOT EXISTS admission_tombstones_idempotency_idx
                ON admission_tombstones(partition_key, idempotency_key)
                WHERE idempotency_key IS NOT NULL;

                CREATE TABLE IF NOT EXISTS state_deltas (
                    id TEXT PRIMARY KEY,
                    partition_key TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    user_id TEXT,
                    agent_id TEXT,
                    workspace_id TEXT,
                    session_id TEXT,
                    claim_key TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    source_event_id TEXT NOT NULL,
                    current_claim_id TEXT NOT NULL,
                    previous_claim_id TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(source_event_id) REFERENCES events(id) ON DELETE CASCADE,
                    FOREIGN KEY(current_claim_id) REFERENCES claims(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY,
                    partition_key TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    user_id TEXT,
                    agent_id TEXT,
                    workspace_id TEXT,
                    session_id TEXT,
                    kind TEXT NOT NULL,
                    text TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    quality REAL NOT NULL,
                    provenance_json TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    archived_at TEXT
                );

                CREATE TABLE IF NOT EXISTS memory_tombstones (
                    partition_key TEXT NOT NULL, id TEXT NOT NULL,
                    memory_table TEXT NOT NULL
                        CHECK(memory_table IN ('events','claims','artifacts')),
                    tenant_id TEXT NOT NULL, namespace TEXT NOT NULL,
                    user_id TEXT, agent_id TEXT, workspace_id TEXT, session_id TEXT,
                    PRIMARY KEY(partition_key, memory_table, id)
                );
                CREATE INDEX IF NOT EXISTS memory_tombstones_scope_idx
                ON memory_tombstones(tenant_id, namespace, id);

                CREATE INDEX IF NOT EXISTS artifacts_scope_idx
                ON artifacts(
                    tenant_id, namespace, user_id, agent_id, workspace_id, session_id, kind
                );

                CREATE TABLE IF NOT EXISTS evolution_records (
                    id TEXT PRIMARY KEY,
                    partition_key TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    user_id TEXT,
                    agent_id TEXT,
                    workspace_id TEXT,
                    session_id TEXT,
                    record_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    feedback_status TEXT NOT NULL DEFAULT 'accepted',
                    parent_id TEXT,
                    idempotency_key TEXT,
                    payload_hash TEXT,
                    corrects_id TEXT,
                    expires_at TEXT,
                    invalidated_at TEXT,
                    occurred_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS proposals (
                    id TEXT PRIMARY KEY,
                    partition_key TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    user_id TEXT,
                    agent_id TEXT,
                    workspace_id TEXT,
                    session_id TEXT,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    claim_id TEXT,
                    state_delta_id TEXT,
                    superseded_claim_id TEXT,
                    reason TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS proposals_scope_idx
                ON proposals(tenant_id, namespace, user_id, agent_id, workspace_id, session_id);

                INSERT OR IGNORE INTO memory_schema(schema_version, installed_at)
                VALUES (1, CURRENT_TIMESTAMP);
                """
            )
            from .operations import sqlite_verification

            connection.executescript(sqlite_verification.SCHEMA)
            from .operations import sqlite_consolidation_outbox

            sqlite_consolidation_outbox.initialize(connection)
            self._migrate_claim_sources(connection)
            self._migrate_evolution_records(connection)
            self._ensure_current_claim_index(connection)
            from .retrieval.sqlite_fact_lookup import initialize_source_references

            initialize_source_references(connection)
            SQLiteClaimHistory(self).initialize(connection)
            for row in connection.execute(
                "SELECT r.* FROM admission_records r LEFT JOIN derived_atom_headers h "
                "ON r.partition_key=h.partition_key AND r.record_id=h.identity "
                "WHERE h.identity IS NULL"
            ).fetchall():
                sqlite_derived.header(
                    connection,
                    MemoryScope(**json.loads(row["scope_json"])),
                    row["record_id"],
                    row["event_id"],
                    row["slot_key"],
                    json.loads(row["payload_json"]),
                    row["version"],
                    routes=False,
                )

            from .retrieval import sqlite_lexical_index

            sqlite_lexical_index.initialize(connection)

    def _enable_wal(self) -> None:
        for attempt in range(8):
            connection = self._connect()
            try:
                connection.execute("PRAGMA journal_mode = WAL")
                return
            except sqlite3.OperationalError as error:
                if "locked" not in str(error).casefold() or attempt == 7:
                    raise
                time.sleep(0.01 * (2**attempt))
            finally:
                connection.close()
    @staticmethod
    def _migrate_evolution_records(connection: sqlite3.Connection) -> None:
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(evolution_records)").fetchall()
        }
        additions = {
            "feedback_status": "TEXT NOT NULL DEFAULT 'accepted'",
            "parent_id": "TEXT",
            "idempotency_key": "TEXT",
            "payload_hash": "TEXT",
            "corrects_id": "TEXT",
            "expires_at": "TEXT",
            "invalidated_at": "TEXT",
        }
        for name, declaration in additions.items():
            if name not in columns:
                connection.execute(
                    f"ALTER TABLE evolution_records ADD COLUMN {name} {declaration}"
                )
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS evolution_records_idempotency_idx
            ON evolution_records(partition_key, record_type, idempotency_key)
            WHERE idempotency_key IS NOT NULL
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS evolution_records_parent_idx
            ON evolution_records(partition_key, parent_id, feedback_status)
            """
        )
        connection.execute(
            "INSERT OR IGNORE INTO memory_schema(schema_version, installed_at) "
            "VALUES (2, CURRENT_TIMESTAMP)"
        )

    def _migrate_claim_sources(self, connection: sqlite3.Connection) -> None:
        rows = connection.execute(
            "SELECT id, tenant_id, namespace, provenance_json FROM claims"
        ).fetchall()
        for row in rows:
            for event_id in dict.fromkeys(_provenance(row["provenance_json"]).source_event_ids):
                event = connection.execute(
                    """
                    SELECT 1 FROM events
                    WHERE id = ? AND tenant_id = ? AND namespace = ?
                    """,
                    (event_id, row["tenant_id"], row["namespace"]),
                ).fetchone()
                if event:
                    connection.execute(
                        "INSERT OR IGNORE INTO claim_sources (claim_id, event_id) VALUES (?, ?)",
                        (row["id"], event_id),
                    )

        orphan_ids = {
            row["id"]
            for row in connection.execute(
                """
                SELECT id FROM claims
                WHERE NOT EXISTS (
                    SELECT 1 FROM claim_sources WHERE claim_sources.claim_id = claims.id
                )
                """
            ).fetchall()
        }
        self._delete_claim_rows(connection, orphan_ids)

        for row in connection.execute("SELECT id FROM claims").fetchall():
            self._sync_claim_source_json(connection, row["id"])

    def _ensure_current_claim_index(self, connection: sqlite3.Connection) -> None:
        connection.execute("DROP INDEX IF EXISTS claims_current_idx")
        duplicate_groups = connection.execute(
            """
            SELECT partition_key, claim_key
            FROM claims
            WHERE status = ?
            GROUP BY partition_key, claim_key
            HAVING COUNT(*) > 1
            """,
            (ClaimStatus.ACTIVE,),
        ).fetchall()

        for group in duplicate_groups:
            rows = connection.execute(
                """
                SELECT id, valid_from, created_at, supersedes
                FROM claims
                WHERE partition_key = ? AND claim_key = ? AND status = ?
                ORDER BY version DESC, valid_from DESC, created_at DESC, id DESC
                """,
                (group["partition_key"], group["claim_key"], ClaimStatus.ACTIVE),
            ).fetchall()
            winner = rows[0]
            losers = rows[1:]
            for loser in losers:
                connection.execute(
                    """
                    UPDATE claims
                    SET status = ?, valid_to = ?, superseded_by = ?
                    WHERE id = ?
                    """,
                    (
                        ClaimStatus.SUPERSEDED,
                        winner["valid_from"],
                        winner["id"],
                        loser["id"],
                    ),
                )
            if losers and not winner["supersedes"]:
                connection.execute(
                    "UPDATE claims SET supersedes = ? WHERE id = ?",
                    (losers[0]["id"], winner["id"]),
                )

        connection.execute(
            """
            CREATE UNIQUE INDEX claims_current_idx
            ON claims(partition_key, claim_key)
            WHERE status = 'active'
            """
        )

    @staticmethod
    def _delete_claim_rows(connection: sqlite3.Connection, claim_ids: set[str]) -> None:
        if not claim_ids:
            return
        placeholders = ",".join("?" for _ in claim_ids)
        params = tuple(claim_ids)
        connection.execute(
            f"UPDATE claims SET supersedes = NULL WHERE supersedes IN ({placeholders})",
            params,
        )
        connection.execute(
            f"UPDATE claims SET superseded_by = NULL WHERE superseded_by IN ({placeholders})",
            params,
        )
        connection.execute(
            f"DELETE FROM claims WHERE id IN ({placeholders})",
            params,
        )

    @staticmethod
    def _sync_claim_source_json(connection: sqlite3.Connection, claim_id: str) -> None:
        row = connection.execute(
            "SELECT provenance_json FROM claims WHERE id = ?", (claim_id,)
        ).fetchone()
        if row is None:
            return
        source_ids = [
            row["event_id"]
            for row in connection.execute(
                "SELECT event_id FROM claim_sources WHERE claim_id = ? ORDER BY rowid",
                (claim_id,),
            ).fetchall()
        ]
        provenance = _provenance(row["provenance_json"])
        updated = Provenance(
            source_event_ids=tuple(source_ids),
            extractor=provenance.extractor,
            provider=provenance.provider,
            model=provenance.model,
            prompt_version=provenance.prompt_version,
            source_uri=provenance.source_uri,
            created_at=provenance.created_at,
        )
        connection.execute(
            "UPDATE claims SET provenance_json = ? WHERE id = ?",
            (_provenance_json(updated), claim_id),
        )

    async def claim_consolidation_intent(
        self, *, scope=None, event_id=None, lease_seconds=60, exclude_event_ids=(),
    ):
        from .operations import sqlite_consolidation_outbox

        async with self.unit_of_work() as uow:
            return await uow.run_sync(
                sqlite_consolidation_outbox.claim, self, scope=scope, event_id=event_id,
                lease_seconds=lease_seconds,
                exclude_event_ids=exclude_event_ids,
            )

    async def consolidation_source_is_live(self, delivery):
        from .operations import sqlite_consolidation_outbox

        async with self.unit_of_work() as uow:
            return await uow.run_sync(
                sqlite_consolidation_outbox.source_is_live, delivery)

    async def consolidation_delivery_is_current(self, delivery):
        from .operations import sqlite_consolidation_outbox

        async with self.unit_of_work() as uow:
            return await uow.run_sync(
                sqlite_consolidation_outbox.delivery_is_current, delivery)

    async def complete_consolidation_intent(self, delivery):
        from .operations import sqlite_consolidation_outbox

        async with self.unit_of_work() as uow:
            return await uow.run_sync(
                sqlite_consolidation_outbox.complete, delivery)

    async def fail_consolidation_intent(self, delivery, error_code):
        from .operations import sqlite_consolidation_outbox

        async with self.unit_of_work() as uow:
            return await uow.run_sync(
                sqlite_consolidation_outbox.fail, delivery, error_code)

    async def consolidation_outbox_status(self, scope=None):
        from .operations import sqlite_consolidation_outbox

        async with self.unit_of_work() as uow:
            return await uow.run_sync(
                sqlite_consolidation_outbox.status, scope)

    async def consolidation_intent_state(self, scope, event_id):
        from .operations import sqlite_consolidation_outbox

        async with self.unit_of_work() as uow:
            return await uow.run_sync(
                sqlite_consolidation_outbox.intent_state, scope, event_id)

    async def pending_consolidation_cancellations(self, *, scope=None, limit=64):
        from .operations import sqlite_consolidation_outbox

        async with self.unit_of_work() as uow:
            return await uow.run_sync(
                sqlite_consolidation_outbox.pending_cancellations, scope=scope, limit=limit
            )

    async def request_consolidation_cancellation(self, scope, event_id):
        from .operations import sqlite_consolidation_outbox

        async with self.unit_of_work() as uow:
            return await uow.run_sync(
                sqlite_consolidation_outbox.request_cancellation, scope, event_id)

    async def ack_consolidation_cancellation(self, cancellation):
        from .operations import sqlite_consolidation_outbox

        async with self.unit_of_work() as uow:
            return await uow.run_sync(
                sqlite_consolidation_outbox.ack_cancellation, cancellation)

    async def fail_consolidation_cancellation(self, cancellation):
        from .operations import sqlite_consolidation_outbox

        async with self.unit_of_work() as uow:
            return await uow.run_sync(
                sqlite_consolidation_outbox.fail_cancellation, cancellation)

    def unit_of_work(self) -> SQLiteMemoryUnitOfWork:
        return SQLiteMemoryUnitOfWork(self)

    @staticmethod
    def restore_generation(gate):
        from .operations.sqlite_restore_readiness import SQLiteRestoreReadiness

        return gate.recovery_generation if type(gate) is SQLiteRestoreReadiness else None

    async def fence_restore_state(self, uow, generation):
        from .operations.sqlite_restore_state import require_generation

        if uow._repository is not self:
            raise ValueError("restore fence requires the repository's own transaction")
        return await uow.run_sync(require_generation, generation)

    async def guard_restore_state(self, generation):
        """Native serving check; recovery maintenance uses the raw UoW separately."""
        from .operations.sqlite_restore_state import require_generation

        def read():
            # A boundary check need not acquire a write lock on normal reads.
            # Census writes/registration additionally check inside their own UoW.
            with closing(self._connect()) as connection:
                return require_generation(connection, generation)

        return await asyncio.to_thread(read)

    @staticmethod
    def _admission_publication_time(
        connection: sqlite3.Connection, scope: MemoryScope
    ) -> str:
        row = connection.execute(
            """SELECT MAX(recorded_at) AS last FROM admission_records
               WHERE json_extract(scope_json, '$.tenant_id') = ?
                 AND json_extract(scope_json, '$.namespace') = ?""",
            (scope.tenant_id, scope.namespace),
        ).fetchone()
        now = utc_now()
        if row["last"] is not None:
            now = max(now, datetime.fromisoformat(row["last"]) + timedelta(microseconds=1))
        return _iso(now)

    @staticmethod
    def _admission_from_row(row: sqlite3.Row) -> dict[str, Any] | None:
        payload = json.loads(row["payload_json"])
        if payload.get("deleted"):
            return None
        return {
            "id": row["record_id"],
            "event_id": row["event_id"],
            "slot_key": row["slot_key"],
            "scope": json.loads(row["scope_json"]),
            "payload": payload,
            "version": row["version"],
            "recorded_at": row["recorded_at"],
        }

    @staticmethod
    def _admission_source_ids(payload: dict[str, Any]) -> set[str]:
        sources: set[str] = set()

        def visit(value: Any) -> None:
            if isinstance(value, dict):
                for key, item in value.items():
                    if key == "source_event_id" and isinstance(item, str):
                        sources.add(item)
                    elif key == "source_event_ids" and isinstance(item, (list, tuple)):
                        sources.update(source for source in item if isinstance(source, str))
                    elif isinstance(item, (dict, list, tuple)):
                        visit(item)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    visit(item)

        visit(payload)
        return sources

    @staticmethod
    def _admission_scope_clause(scope: MemoryScope) -> tuple[str, tuple[Any, ...]]:
        clauses = ["json_extract(scope_json, '$.tenant_id') = ?",
                   "json_extract(scope_json, '$.namespace') = ?"]
        params: list[Any] = [scope.tenant_id, scope.namespace]
        for key in ("user_id", "agent_id", "workspace_id", "session_id"):
            clauses.append(
                f"(json_extract(scope_json, '$.{key}') IS NULL "
                f"OR json_extract(scope_json, '$.{key}') = ?)"
            )
            params.append(getattr(scope, key))
        return " AND ".join(clauses), tuple(params)

    def _read_admission_records(
        self,
        connection: sqlite3.Connection,
        scope: MemoryScope,
        *,
        slot_key: str | None = None,
        exact: bool = False,
        barriers: bool = False,
    ) -> tuple[dict[str, Any], ...]:
        if exact:
            where, params = "partition_key = ?", (scope.partition_key(),)
        else:
            where, params = self._admission_scope_clause(scope)
        if slot_key is not None:
            where += " AND slot_key = ?"
            params = (*params, slot_key)
        visibility = "COALESCE(json_extract(payload_json, '$.deleted'), 0) = 0"
        if barriers:
            visibility += " OR json_type(payload_json, '$.contribution_barrier') = 'array'"
        rows = connection.execute(
            f"SELECT * FROM admission_records WHERE {where} AND ({visibility}) "
            "ORDER BY record_id LIMIT 1025",
            params,
        ).fetchall()
        if len(rows) > 1024:
            from .retrieval.fact_lookup import FactGroupOverflow
            raise FactGroupOverflow("admission record limit exceeded; narrow the requested slot")
        return tuple(
            self._admission_from_row(row) or {
                "id": row["record_id"], "event_id": row["event_id"],
                "slot_key": row["slot_key"], "scope": json.loads(row["scope_json"]),
                "payload": json.loads(row["payload_json"]), "version": row["version"],
                "recorded_at": row["recorded_at"],
            } for row in rows
        )

    async def admission_records(
        self, scope: MemoryScope, *, slot_key: str | None = None
    ) -> tuple[dict[str, Any], ...]:
        def read():
            with self._connection() as connection:
                return self._read_admission_records(connection, scope, slot_key=slot_key)
        return await asyncio.to_thread(read)

    async def admission_snapshot(self, scope: MemoryScope) -> tuple[dict[str, Any], ...]:
        """Read visible records and their versions from one database snapshot."""
        def read():
            with self._connection() as connection:
                connection.execute("BEGIN")
                return self._admission_snapshot(connection, scope)
        return await asyncio.to_thread(read)

    async def admission_state_snapshot(self, scope, *, known_at):
        from .retrieval.atom_state import select_record_snapshots
        from .retrieval.temporal_history import aware

        known_at = aware(known_at, "known_at")
        def read():
            with self._connection() as connection:
                connection.execute("BEGIN")
                rows = self._admission_snapshot(connection, scope, known_at=known_at)
                return select_record_snapshots(rows, known_at)
        return await asyncio.to_thread(read)

    def _admission_snapshot(self, connection, scope, *, known_at=None, slot_key=None):
        from .retrieval.atom_state import current_snapshot_versions

        records = self._read_admission_records(
            connection, scope, barriers=True, slot_key=slot_key, exact=slot_key is not None,
        )
        if not records:
            return ()
        by_id = current_snapshot_versions(records, known_at)
        ids = tuple(record["id"] for record in records if record["id"] not in by_id)
        if ids:
            placeholders = ",".join("?" for _ in ids)
            versions = connection.execute(
                "SELECT record_id, version, payload_json, recorded_at FROM admission_versions "
                f"WHERE record_id IN ({placeholders}) ORDER BY record_id, version", ids,
            ).fetchall()
            by_id.update({identity: [] for identity in ids})
            for version in versions:
                by_id[version["record_id"]].append({
                    "version": version["version"],
                    "payload": json.loads(version["payload_json"]),
                    "recorded_at": version["recorded_at"],
                })
        return tuple({**record, "versions": by_id[record["id"]]} for record in records)

    async def admission_record(
        self, scope: MemoryScope, record_id: str
    ) -> dict[str, Any] | None:
        def read():
            where, params = self._admission_scope_clause(scope)
            with self._connection() as connection:
                row = connection.execute(
                    f"SELECT * FROM admission_records WHERE {where} AND record_id = ?",
                    (*params, record_id),
                ).fetchone()
                return self._admission_from_row(row) if row else None
        return await asyncio.to_thread(read)

    async def admission_record_versions(
        self, scope: MemoryScope, record_id: str
    ) -> tuple[dict[str, Any], ...]:
        def read():
            where, params = self._admission_scope_clause(scope)
            with self._connection() as connection:
                connection.execute("BEGIN")
                row = connection.execute(
                    f"SELECT * FROM admission_records WHERE {where} AND record_id = ?",
                    (*params, record_id),
                ).fetchone()
                if row is None or self._admission_from_row(row) is None:
                    return ()
                rows = connection.execute(
                    "SELECT * FROM admission_versions WHERE record_id = ? ORDER BY version",
                    (record_id,),
                ).fetchall()
                return tuple({
                    "id": item["record_id"],
                    "version": item["version"],
                    "payload": json.loads(item["payload_json"]),
                    "recorded_at": item["recorded_at"],
                } for item in rows)
        return await asyncio.to_thread(read)

    async def admission_protected_sources(self, scope: MemoryScope) -> tuple[str, ...]:
        """Return all governed source IDs, including terminal and erased sources."""
        def read():
            with self._connection() as connection:
                connection.execute("BEGIN")
                return self._admission_protected_sources(connection, scope)
        return await asyncio.to_thread(read)

    def _admission_protected_sources(self, connection, scope):
        choices = [(None,) if value is None else (None, value) for value in (
            scope.user_id, scope.agent_id, scope.workspace_id, scope.session_id
        )]
        partitions = tuple(sorted({
            MemoryScope(scope.tenant_id, scope.namespace, *values).partition_key()
            for values in product(*choices)
        }))

        placeholders = ",".join("?" for _ in partitions)
        rows = connection.execute(
            "SELECT id FROM events "
            f"WHERE partition_key IN ({placeholders}) "
            "AND event_type IN ('memory.atom', 'memory.atom.verification') "
            "UNION SELECT event_id AS id FROM admission_tombstones "
            f"WHERE partition_key IN ({placeholders}) "
            "UNION SELECT event_id AS id FROM admission_records "
            f"WHERE partition_key IN ({placeholders})",
            (*partitions, *partitions, *partitions),
        ).fetchall()
        protected = {row["id"] for row in rows}
        records = connection.execute(
            "SELECT payload_json FROM admission_records "
            f"WHERE partition_key IN ({placeholders})", partitions,
        ).fetchall()
        for record in records:
            protected.update(self._admission_source_ids(json.loads(record["payload_json"])))
        references = connection.execute(
            "SELECT id, metadata_json FROM events "
            f"WHERE partition_key IN ({placeholders}) "
            "AND json_type(metadata_json, '$.source_event_ids') = 'array'",
            partitions,
        ).fetchall()
        dependents: dict[str, set[str]] = {}
        for reference in references:
            for source_id in json.loads(reference["metadata_json"])["source_event_ids"]:
                if isinstance(source_id, str):
                    dependents.setdefault(source_id, set()).add(reference["id"])
        pending = deque(protected)
        while pending:
            for dependent in dependents.get(pending.popleft(), ()):
                if dependent not in protected:
                    protected.add(dependent)
                    pending.append(dependent)
        return tuple(sorted(protected))

    def load_recent_event_evidence(self, scope: MemoryScope, *, limit: int):
        """Compatibility browse API, preserving newest-first exact-scope ordering."""
        return self._load_event_evidence(scope, "", limit=limit, recent=True)

    def load_indexed_event_evidence(self, scope: MemoryScope, query_text: str, *, limit: int):
        """Retrieve ranked, exact-scope source spans before hydrating bounded evidence."""
        return self._load_event_evidence(scope, query_text, limit=limit)

    def _load_event_evidence(self, scope, query_text, *, limit, recent=False):
        from .retrieval import sqlite_lexical_index as index
        from .retrieval.lexical import EvidenceItem
        from .retrieval.scoped_lexical import ScopedEvidenceItem

        if type(limit) is not int or not 1 <= limit <= 512:
            raise ValueError("limit must be between 1 and 512")
        with self._connection() as connection:
            index.prepare_read(connection)
            if recent:
                locators = connection.execute(
                    "SELECT c.chunk_id,c.source_id,c.owner_id,0.0 AS overlap "
                    "FROM events e CROSS JOIN lexical_chunks c ON c.source_id=e.id "
                    "AND c.source_table='events' AND c.span_start=0 "
                    "WHERE e.partition_key=? AND e.archived_at IS NULL "
                    "ORDER BY e.occurred_at DESC,e.id DESC LIMIT ?",
                    (scope.partition_key(), limit),
                ).fetchall()
            else:
                locators = index.candidates(
                    connection, scope, query_text, source_table="events", limit=limit,
                    eligibility="events.archived_at IS NULL", exact=True,
                )
            return tuple(
                ScopedEvidenceItem(
                    scope=self._scope_from_row(row),
                    evidence=EvidenceItem(
                        item=MemoryItem(
                            row["id"], MemoryKind.EVENT, row["content"], overlap,
                            _datetime(row["occurred_at"]) or utc_now(),
                            {"event_type": row["event_type"],
                             "source_event_ids": (row["id"],), **index.lineage(row)},
                        ),
                        channel=MemoryChannel.EPISODIC,
                        source_event_ids=(row["id"],),
                    ),
                )
                for row, overlap in index.hydrate_events(connection, locators)
            )

    async def claims_at(self, scope, *, valid_at, known_at):
        return await asyncio.to_thread(self._claims_at_sync, scope, valid_at, known_at)

    def _claims_at_sync(self, scope, valid_at, known_at):
        with self._connection() as connection:
            connection.execute("BEGIN")
            return SQLiteClaimHistory(self).read(connection, scope, valid_at, known_at)

    async def save_fact_lookup_trace(self, trace):
        from .retrieval.trace import persist_trace

        async with SQLiteMemoryUnitOfWork(self, sync_lexical=False) as uow:
            return await persist_trace(uow, trace)

    async def read_fact_group(self, scope, group, *, valid_at, known_at):
        from .retrieval.sqlite_fact_lookup import read_fact_group

        return await asyncio.to_thread(read_fact_group, self, scope, group, valid_at, known_at)

    async def read_fact_pair(self, scope, groups, *, valid_at, known_at):
        from .retrieval.sqlite_fact_lookup import read_fact_pair

        return await asyncio.to_thread(read_fact_pair, self, scope, groups, valid_at, known_at)

    async def bounded_legacy_claims(
        self, scope, *, limit, valid_at, known_at,
    ):
        def read():
            with self._connection() as connection:
                connection.execute("BEGIN")
                protected_sources = self._admission_protected_sources(connection, scope)
                return SQLiteClaimHistory(self).read(
                    connection, scope, valid_at, known_at, limit=limit,
                    legacy_only=True, protected_sources=protected_sources,
                )
        return await asyncio.to_thread(read)

    async def current_claims(self, scope: MemoryScope) -> Sequence[Claim]:
        return await asyncio.to_thread(self._current_claims_sync, scope)

    async def list_feedback(
        self,
        scope: MemoryScope,
        record_type: str,
        limit: int,
        after_id: str | None = None,
    ) -> Sequence[dict[str, object]]:
        return await asyncio.to_thread(
            self._list_feedback_sync, scope, record_type, limit, after_id
        )

    def _list_feedback_sync(
        self,
        scope: MemoryScope,
        record_type: str,
        limit: int,
        after_id: str | None,
    ) -> Sequence[dict[str, object]]:
        partition_key = scope.partition_key()
        with self._connection() as connection:
            cursor_clause = ""
            params: list[object] = [partition_key, record_type]
            if after_id:
                anchor = connection.execute(
                    """
                    SELECT occurred_at, id FROM evolution_records
                    WHERE partition_key = ? AND record_type = ? AND id = ?
                    """,
                    (partition_key, record_type, after_id),
                ).fetchone()
                if anchor is None:
                    raise ValueError("feedback pagination cursor is invalid")
                cursor_clause = (
                    "AND (occurred_at < ? OR (occurred_at = ? AND id < ?))"
                )
                params.extend((anchor["occurred_at"], anchor["occurred_at"], anchor["id"]))
            rows = connection.execute(
                f"""
                SELECT * FROM evolution_records
                WHERE partition_key = ? AND record_type = ? {cursor_clause}
                ORDER BY occurred_at DESC, id DESC LIMIT ?
                """,
                (*params, limit),
            ).fetchall()
        return tuple(self._feedback_from_row(row) for row in rows)

    def _current_claims_sync(self, scope: MemoryScope) -> Sequence[Claim]:
        now = utc_now()
        return self._claims_at_sync(scope, now, now)

    async def search(self, query: MemoryQuery, limit: int) -> Sequence[MemoryItem]:
        return await asyncio.to_thread(self._search_sync, query, limit)

    async def guard_retrieval_delivery(self, query, bundle, *, pipeline=False):
        """Authorize the final packed response in a fresh, single read snapshot."""
        from .retrieval.sqlite_delivery_guard import guard_delivery

        return await asyncio.to_thread(guard_delivery, self, query, bundle, pipeline=pipeline)

    async def expand_source_context(
        self, query: MemoryQuery, ranked_events: Sequence[MemoryItem], limit: int,
    ) -> Sequence[MemoryItem]:
        """Optional bounded context expansion after native candidate reranking."""
        return await asyncio.to_thread(
            self._expand_source_context_sync, query, ranked_events, limit,
        )

    def _expand_source_context_sync(self, query, ranked_events, limit):
        from .retrieval import sqlite_lexical_index as index
        from .retrieval.sqlite_source_context import expand_source_context

        where, params = self._visible_scope_clause(query.scope)
        with self._connection() as connection:
            index.prepare_read(connection)
            return expand_source_context(
                connection, query, ranked_events, limit, scope_clause=where, scope_params=params,
            )

    def _search_sync(self, query: MemoryQuery, limit: int) -> Sequence[MemoryItem]:
        from .retrieval import sqlite_lexical_index as index
        from .retrieval.analyzer import QUERY_ANCHOR_POLICY_VERSION, query_content_anchors
        from .retrieval.candidate_selection import balanced_candidates

        if type(limit) is not int or limit < 1:
            raise ValueError("limit must be a positive integer")
        pool = min(index.MAX_CANDIDATES, max(32, limit * 4))
        anchors = query_content_anchors(query.text)
        fallback = False
        now = utc_now()
        with self._connection() as connection:
            index.prepare_read(connection)
            candidates = self._native_lexical_candidates(connection, query, pool, now, anchors)
            if anchors and not candidates:
                # Retry only after every enabled representation is empty. A
                # claim-only miss must not inject noise beside a real event hit.
                fallback = True
                candidates = self._native_lexical_candidates(connection, query, pool, now, ())
        mode = "full_query_fallback" if fallback else "required" if anchors else "unrestricted"
        return balanced_candidates(tuple(replace(item, metadata={
            **item.metadata,
            "query_anchor_policy": QUERY_ANCHOR_POLICY_VERSION,
            "query_anchor_count": len(anchors),
            "query_anchor_mode": mode,
        }) for item in candidates), limit)

    def _native_lexical_candidates(self, connection, query, pool, now, anchor_terms):
        """Collect governed native branches under one admission policy/snapshot."""
        from .retrieval import sqlite_lexical_index as index
        from .retrieval.query_facets import query_facets

        candidates: list[MemoryItem] = []
        historical = query.valid_at is not None or query.known_at is not None
        if MemoryChannel.SEMANTIC in query.channels:
            probes = query_facets(query.text) if self._enable_query_facets else ()
            candidates.extend(self._lexical_claim_candidates(
                connection, query, pool, query.valid_at or now, query.known_at or now,
                anchor_terms=anchor_terms, facet=probes[0] if probes else None,
            ))
            if not historical:
                where, params = self._visible_scope_clause(query.scope)
                locators = index.candidates(
                    connection, query.scope, query.text, source_table="events", limit=pool,
                    eligibility=f"events.archived_at IS NULL AND {where}", params=params,
                    context_chunks=4, anchor_terms=anchor_terms,
                )
                for row, overlap in index.hydrate_events(connection, locators):
                    candidates.append(MemoryItem(
                        id=row["id"], kind=MemoryKind.EVENT, text=row["content"],
                        score=0.8 * overlap + 0.05,
                        occurred_at=_datetime(row["occurred_at"]) or now,
                        metadata={"channel": MemoryChannel.SEMANTIC,
                                  "event_type": row["event_type"],
                                  "source_event_ids": (row["id"],), **index.lineage(row)},
                    ))
        if not historical and query.channels:
            rows = self._lexical_artifact_rows(
                connection, query.scope, query.text, query.channels, pool,
                anchor_terms=anchor_terms,
            )
            for row, overlap, lineage in rows:
                kind = MemoryKind(row["kind"])
                block = self._block_from_row(row) if kind == MemoryKind.BLOCK else None
                channel = block.channel if block else (
                    MemoryChannel.EPISODIC if kind == MemoryKind.EPISODE
                    else MemoryChannel.PROCEDURAL
                )
                provenance = _provenance(row["provenance_json"])
                candidates.append(MemoryItem(
                    id=row["id"], kind=kind, text=row["indexed_text"],
                    score=0.75 * overlap + 0.25 * row["quality"],
                    occurred_at=_datetime(row["occurred_at"]) or now,
                    metadata={"channel": channel, "status": row["status"],
                              "version": row["version"],
                              "token_budget": block.token_budget if block else None,
                              "source_event_ids": provenance.source_event_ids, **lineage},
                ))
        return tuple(candidates)

    def _lexical_claim_candidates(
        self, connection, query, limit, valid_at, known_at, *, anchor_terms=None, facet=None,
    ):
        from .retrieval import sqlite_lexical_index as index
        from .retrieval.candidate_selection import rank_candidate_routes
        from .retrieval.query_facets import MAX_PROBE_CANDIDATES, QUERY_FACET_POLICY
        from .retrieval.temporal_history import TemporalHistoryUnavailable, aware, load_claim

        valid_at, known_at = aware(valid_at, "valid_at"), aware(known_at, "known_at")
        where, params = self._visible_scope_clause(query.scope)
        keys = index.partitions(query.scope)
        key_marks = ",".join("?" for _ in keys)
        legacy = connection.execute(
            "SELECT MIN(observed_at) AS floor FROM claim_observations "
            f"WHERE legacy=1 AND partition_key IN ({key_marks}) AND EXISTS ("
            f"SELECT 1 FROM claims WHERE id=claim_observations.claim_id AND {where} "
            "AND archived_at IS NULL)", (*keys, *params),
        ).fetchone()
        if legacy["floor"] and known_at < datetime.fromisoformat(legacy["floor"]):
            raise TemporalHistoryUnavailable("knowledge time predates the available temporal history")
        eligibility = (
            "EXISTS (SELECT 1 FROM claims WHERE id=claim_versions.claim_id "
            f"AND {where} AND archived_at IS NULL) "
            "AND system_from<=? AND (system_to IS NULL OR ?<system_to) "
            "AND valid_from<=? AND (valid_to IS NULL OR ?<valid_to) "
            "AND EXISTS (SELECT 1 FROM json_each(claim_versions.payload_json,"
            "'$.provenance.source_event_ids') evidence JOIN events e ON e.id=evidence.value "
            "WHERE e.archived_at IS NULL)"
        )
        eligibility_params = (*params, known_at.isoformat(), known_at.isoformat(),
                              valid_at.isoformat(), valid_at.isoformat())
        literal = index.candidates(
            connection, query.scope, query.text, source_table="claim_versions", limit=limit,
            eligibility=eligibility, params=eligibility_params, anchor_terms=anchor_terms,
        )
        probe_limit = min(MAX_PROBE_CANDIDATES, max(1, limit // 4))
        probe = index.candidates(
            connection, query.scope, facet.text, source_table="claim_versions",
            limit=probe_limit,
            eligibility=eligibility, params=eligibility_params,
            required_term_groups=facet.required_groups,
        ) if facet else ()
        # Only bounded locator headers are merged. Duplicate/empty lanes lend
        # their slots before the unchanged evidence hydration cap is applied.
        locators = rank_candidate_routes(
            literal, probe, probe_name=facet.name, limit=limit,
            identity=lambda locator: locator["owner_id"],
        ) if probe else ((locator, None, ()) for locator in literal)
        facet_metadata = {"query_facet_policy": QUERY_FACET_POLICY,
                          "query_facet": facet.name,
                          "query_facet_probe_limit": probe_limit,
                          "query_facet_locator_count": len(probe),
                          "query_facet_group_count": len(facet.required_groups),
                          "query_facet_hydration_limit": limit} if facet else {}
        candidates = []
        for locator, route_rank, routes in locators:
            row = connection.execute(
                "SELECT v.*,c.chunk_id,c.source_revision,c.span_start,c.span_end,c.source_chars "
                "FROM claim_versions v JOIN lexical_chunks c ON c.source_id=v.revision_id "
                "AND c.source_table='claim_versions' WHERE c.chunk_id=?", (locator["chunk_id"],),
            ).fetchone()
            claim = load_claim(row["payload_json"])
            sources = tuple(source_id for source_id in claim.provenance.source_event_ids
                            if connection.execute(
                                "SELECT 1 FROM events WHERE id=? AND archived_at IS NULL",
                                (source_id,),
                            ).fetchone())
            if not sources:
                continue
            claim = replace(
                claim, provenance=replace(claim.provenance, source_event_ids=sources),
                system_from=datetime.fromisoformat(row["system_from"]),
                system_to=_datetime(row["system_to"]),
            )
            item = temporal_candidates((claim,), query.text, 1)[0]
            route_metadata = {
                "candidate_route_rank": route_rank, "candidate_routes": routes,
            } if route_rank is not None else {}
            candidates.append(replace(
                item, text=claim.text[row["span_start"]:row["span_end"]],
                metadata={**item.metadata, **index.lineage(row),
                          "lexical_score": locator["rank_score"],
                          "lexical_ranker": "scoped-bm25/1",
                          "source_revision_id": row["revision_id"],
                          **facet_metadata, **route_metadata},
            ))
        return tuple(candidates)

    def _lexical_artifact_rows(
        self, connection, scope, text, channels, limit, *, blocks_only=False, anchor_terms=None,
    ):
        from .retrieval import sqlite_lexical_index as index

        where, params = self._visible_scope_clause(scope)
        kinds = []
        if not blocks_only:
            if MemoryChannel.EPISODIC in channels:
                kinds.append("artifacts.kind='episode'")
            if MemoryChannel.PROCEDURAL in channels:
                kinds.append("artifacts.kind='procedure'")
        if channels:
            marks = ",".join("?" for _ in channels)
            kinds.append(
                "(artifacts.kind='block' AND (CASE WHEN json_type(payload_json,'$.channel') "
                "IS NULL THEN 'semantic' ELSE json_extract(payload_json,'$.channel') END) "
                f"IN ({marks}))"
            )
            params = (*params, *channels)
        if not kinds:
            return ()
        locators = []
        as_of = utc_now()
        offset = 0
        while len(locators) < limit and offset < index.MAX_CANDIDATES:
            page_size = min(limit - len(locators), index.MAX_CANDIDATES - offset)
            page = index.candidates(
                connection, scope, text, source_table="artifacts", limit=page_size,
                eligibility=f"{where} AND ({' OR '.join(kinds)}) AND {self._artifact_validity_sql()}",
                params=params, offset=offset, anchor_terms=anchor_terms,
            )
            # Validate dependency headers before the evidence hydration limit.
            # Rejected legacy rows do not consume the accepted candidate budget.
            live = self._live_artifact_ids(
                connection, scope, [row["owner_id"] for row in page], as_of=as_of
            )
            locators.extend(row for row in page if row["owner_id"] in live)
            offset += len(page)
            if len(page) < page_size:
                break
        else:
            if len(locators) < limit and index.candidates(
                connection, scope, text, source_table="artifacts", limit=1,
                eligibility=f"{where} AND ({' OR '.join(kinds)}) AND {self._artifact_validity_sql()}",
                params=params, offset=offset, anchor_terms=anchor_terms,
            ):
                raise ValueError("artifact lexical validation capacity exceeded")
        rows = []
        for locator in locators:
            row = connection.execute(
                "SELECT a.*,c.chunk_id,c.source_revision,c.span_start,c.span_end,c.source_chars,"
                "CAST(substr(CAST(a.text AS BLOB),c.byte_start+1,c.byte_end-c.byte_start) "
                "AS TEXT) AS indexed_text "
                "FROM artifacts a JOIN lexical_chunks c ON c.source_id=a.id "
                "AND c.source_table='artifacts' WHERE c.chunk_id=?", (locator["chunk_id"],),
            ).fetchone()
            if row is not None:
                rows.append((row, locator["overlap"], {
                    **index.lineage(row), "lexical_score": locator["rank_score"],
                    "lexical_ranker": "scoped-bm25/1",
                }))
        return tuple(rows)

    def _live_artifact_ids(self, connection, scope, identities, *, as_of=None):
        """Resolve the dependency graph without loading candidate evidence bodies."""
        now = as_of or utc_now()
        graph = []
        pending, seen = set(identities), set()
        while pending:
            batch = set(sorted(pending)[:256])
            pending.difference_update(batch)
            seen.update(batch)
            rows = self._artifact_dependency_rows(
                connection, scope, batch, tombstones=True, metadata_only=True
            )
            graph.extend(rows)
            for row in rows:
                pending.update(dependency_ids(row) - seen)
        current = sqlite_current_claim_ids(
            connection, graph, valid_at=now, known_at=now
        )
        validity = ArtifactValidity(graph, current_claim_ids=current)
        return {row["id"] for row in graph if row["table"] == "artifacts"
                and row["id"] in identities and validity.accepts(row)}

    @staticmethod
    def _artifact_validity_sql() -> str:
        """Apply the same fail-closed evidence checks before every read/limit."""
        visibility = " AND ".join(
            f"(source.{field} IS NULL OR source.{field} = artifacts.{field})"
            for field in ("user_id", "agent_id", "workspace_id", "session_id")
        )

        def sources_valid(document, path):
            array = (
                f"CASE WHEN json_valid({document}) THEN CASE "
                f"WHEN json_type({document}, '{path}') = 'array' "
                f"THEN json_extract({document}, '{path}') ELSE '[]' END ELSE '[]' END"
            )
            return (
                f"json_array_length({array}) > 0 "
                f"AND NOT EXISTS (SELECT 1 FROM json_each({array}) evidence "
                "WHERE evidence.type != 'text' OR NOT EXISTS (SELECT 1 FROM events source "
                "WHERE source.id = evidence.value AND source.archived_at IS NULL "
                "AND source.tenant_id = artifacts.tenant_id "
                f"AND source.namespace = artifacts.namespace AND {visibility}))"
            )

        provenance = sources_valid("artifacts.provenance_json", "$.source_event_ids")
        block_sources = sources_valid("artifacts.payload_json", "$.event_ids")
        return (
            "artifacts.archived_at IS NULL AND artifacts.status IN ('active', 'candidate') "
            f"AND ({provenance}) AND (artifacts.kind != 'block' OR "
            f"(artifacts.status = 'active' AND {block_sources}))"
        )

    async def read_block(self, scope: MemoryScope, block_id: str) -> MemoryBlock | None:
        return await asyncio.to_thread(self._read_block_sync, scope, block_id)

    def _read_block_sync(self, scope: MemoryScope, block_id: str) -> MemoryBlock | None:
        where, params = self._visible_scope_clause(scope)
        with self._connection() as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                f"SELECT * FROM artifacts WHERE {where} AND id = ? AND kind = ? "
                f"AND {self._artifact_validity_sql()}",
                (*params, block_id, MemoryKind.BLOCK),
            ).fetchone()
            if row and not self._live_artifact_rows(connection, scope, [row]):
                row = None
        return self._block_from_row(row) if row else None

    async def search_blocks(
        self,
        scope: MemoryScope,
        text: str,
        channels: Sequence[MemoryChannel],
        limit: int,
    ) -> Sequence[MemoryBlock]:
        return await asyncio.to_thread(self._search_blocks_sync, scope, text, channels, limit)

    def _search_blocks_sync(
        self,
        scope: MemoryScope,
        text: str,
        channels: Sequence[MemoryChannel],
        limit: int,
    ) -> Sequence[MemoryBlock]:
        from .retrieval import sqlite_lexical_index as index

        if type(limit) is not int or limit < 1:
            raise ValueError("limit must be a positive integer")
        with self._connection() as connection:
            index.prepare_read(connection)
            rows = self._lexical_artifact_rows(
                connection, scope, text, channels,
                min(index.MAX_CANDIDATES, max(32, limit * 4)), blocks_only=True,
            )
            return tuple(self._block_from_row(row) for row, _, _ in rows[:limit])

    async def forget(self, request: ForgetRequest) -> ForgetResult:
        async with self.unit_of_work() as uow:
            return await uow.run_sync(self._forget_on_connection, request)

    async def guarded_forget(self, request: ForgetRequest) -> ForgetResult:
        from .operations.restore_readiness import serving_write

        async with serving_write(self) as uow:
            return await uow.run_sync(self._forget_on_connection, request)

    async def guarded_forget_block(self, request: ForgetRequest) -> ForgetResult:
        from .operations.block_forget import SQLITE_BLOCK_LOOKUP, block_parameters
        from .operations.restore_readiness import serving_write

        params = block_parameters(request)

        def apply(connection):
            if connection.execute(SQLITE_BLOCK_LOOKUP, params).fetchone() is None:
                return ForgetResult(0, 0, 0, request.mode)
            return self._forget_on_connection(connection, request)

        async with serving_write(self) as uow:
            return await uow.run_sync(apply)

    def _forget_admission_records(
        self, connection: sqlite3.Connection, request: ForgetRequest
    ) -> set[str]:
        where = "partition_key = ?"
        params: tuple[Any, ...] = (request.scope.partition_key(),)
        if not request.all_in_scope:
            placeholders = ",".join("?" for _ in request.memory_ids)
            where += f" AND id IN ({placeholders})"
            params = (*params, *request.memory_ids)
        events = connection.execute(
            f"SELECT id, partition_key, idempotency_key FROM events WHERE {where}", params
        ).fetchall()
        event_ids = {row["id"] for row in events}
        connection.executemany(
            """INSERT OR IGNORE INTO admission_tombstones
               (partition_key, event_id, idempotency_key) VALUES (?, ?, ?)""",
            ((row["partition_key"], row["id"], row["idempotency_key"]) for row in events),
        )
        claim_ids = {row["id"] for row in connection.execute(
            f"SELECT id FROM claims WHERE {where}", params
        ).fetchall()}
        rows = connection.execute(
            """SELECT * FROM admission_records
               WHERE json_extract(scope_json, '$.tenant_id') = ?
                 AND json_extract(scope_json, '$.namespace') = ?
                 AND COALESCE(json_extract(payload_json, '$.deleted'), 0) = 0""",
            (request.scope.tenant_id, request.scope.namespace),
        ).fetchall()
        from .contribution_state import erased_payload, scrub_transitions
        from .evidence_support import scrub_support

        def scrub(payload):
            first = scrub_support(payload, event_ids)
            return scrub_transitions(payload, event_ids) or first

        # Records above already enforce the tenant, namespace and live-state
        # boundary. Read each history once, accumulating dependencies only
        # *after* auxiliary support has been scrubbed from that snapshot.
        # Retain serialized payloads only. Expanding every current record into
        # Python objects at once would negate the bounded history read.
        payloads = {r["record_id"]: r["payload_json"] for r in rows}
        dependencies = {r["record_id"]: ({r["event_id"]}, set()) for r in rows}
        contributions, needs_scrub, changed_ids = set(), set(), set()

        def collect(record_id, snapshot):
            sources, published = dependencies[record_id]
            sources.update(self._admission_source_ids(snapshot))
            if isinstance(snapshot.get("claim_id"), str):
                published.add(snapshot["claim_id"])

        for row in rows:
            record_id = row["record_id"]
            payload = json.loads(payloads[record_id])
            if payload.get("contribution"):
                contributions.add(record_id)
            if (payload.get("qualification") or payload.get("transitions")) and (
                row["event_id"] not in event_ids
            ):
                needs_scrub.add(record_id)
                if scrub(payload):
                    changed_ids.add(record_id)
                    payloads[record_id] = canonical_json(payload)
            collect(record_id, payload)

        for version in self._admission_dependency_versions(connection, payloads):
            record_id = version["record_id"]
            past = json.loads(version["payload_json"])
            if record_id in needs_scrub and scrub(past):
                changed_ids.add(record_id)
                connection.execute(
                    "UPDATE admission_versions SET payload_json=? "
                    "WHERE record_id=? AND version=?",
                    (canonical_json(past), record_id, version["version"]),
                )
            collect(record_id, past)

        # New versions repeat the scrubbed current payload, already counted.
        # Publish them only after paging through all pre-existing versions.
        if changed_ids:
            scrubbed_at = self._admission_publication_time(connection, request.scope)
            for row in rows:
                record_id = row["record_id"]
                if record_id not in changed_ids:
                    continue
                payload_json = canonical_json(json.loads(payloads[record_id]))
                version = row["version"] + 1
                connection.execute(
                    "UPDATE admission_records SET payload_json=?,version=?,recorded_at=? "
                    "WHERE record_id=?",
                    (payload_json, version, scrubbed_at, record_id),
                )
                connection.execute(
                    "INSERT INTO admission_versions "
                    "(record_id,version,partition_key,payload_json,recorded_at) "
                    "VALUES (?,?,?,?,?)",
                    (record_id, version, row["partition_key"], payload_json, scrubbed_at),
                )
        invalidated: set[str] = set()
        invalidated_slots: set[tuple[str, str]] = set()
        changed = True
        while changed:
            changed = False
            for row in rows:
                if row["record_id"] in invalidated:
                    continue
                sources, published = dependencies[row["record_id"]]
                targeted = row["partition_key"] == request.scope.partition_key() and (
                    request.all_in_scope or row["record_id"] in request.memory_ids
                )
                slot = (row["partition_key"], row["slot_key"])
                if (
                    targeted or sources & event_ids or published & claim_ids
                    or slot in invalidated_slots
                ):
                    invalidated.add(row["record_id"])
                    # Without rebuilding from independent evidence, removing a later
                    # update must not silently resurrect an older value in this slot.
                    if row["record_id"] not in contributions:
                        invalidated_slots.add(slot)
                    claim_ids.update(published)
                    changed = True
        deleted_at = (
            self._admission_publication_time(connection, request.scope) if invalidated else None
        )
        for record_id in invalidated:
            # Keep only terminal identity metadata so a stale worker cannot recreate this ID.
            connection.execute(
                "DELETE FROM admission_versions WHERE record_id = ?", (record_id,)
            )
            connection.execute(
                """UPDATE admission_records
                   SET payload_json = ?, version = version + 1, recorded_at = ?
                   WHERE record_id = ?""",
                (canonical_json(erased_payload(json.loads(payloads[record_id]))), deleted_at, record_id),
            )
        from .operations import sqlite_index

        sqlite_index.invalidate_records(connection, invalidated)
        return claim_ids

    @staticmethod
    def _admission_dependency_versions(connection, record_ids):
        """Bound both the SQL parameter count and history rows held during scrubbing."""
        for ids in batched(record_ids, 128):
            placeholders = ",".join("?" for _ in ids)
            cursor = ()
            while True:
                after = " AND (record_id, version) > (?, ?)" if cursor else ""
                # Finish the SELECT before the caller mutates payloads. The
                # primary key is stable across updates in this write transaction.
                page = connection.execute(
                    "SELECT record_id, version, payload_json FROM admission_versions "
                    f"WHERE record_id IN ({placeholders}){after} "
                    "ORDER BY record_id, version LIMIT 257",
                    (*ids, *cursor),
                ).fetchall()
                yield from page[:256]
                if len(page) <= 256:
                    break
                cursor = (page[255]["record_id"], page[255]["version"])

    def _artifact_dependency_rows(
        self, connection, scope, identities=None, *, tombstones=False, lock=False, metadata_only=False
    ):
        rows = []
        tables = [
            ("events", ", archived_at"), ("claims", ", provenance_json, archived_at, status"),
            ("artifacts", ", payload_json, provenance_json, archived_at, status, kind"),
            ("evolution_records", ", payload_json, parent_id, feedback_status, invalidated_at"),
        ]
        if tombstones:
            tables.append(("memory_tombstones", ", memory_table"))
        for table, columns in tables:
            if metadata_only and "payload_json" in columns:
                # These are the typed dependency/lineage fields consumed by
                # ArtifactValidity, never body/content/summary evidence fields.
                fields = (
                    "event_ids", "source_event_ids", "source_claim_ids", "source_episode_ids",
                    "counterexample_episode_ids", "decision_ids", "outcome_ids",
                    "retrieval_trace_ids", "used_memory_ids", "memory_ids",
                    "returned_memory_ids", "procedure_ids", "bundle_id", "decision_id",
                    "outcome_id", "evaluation_id", "corrects_id", "redacted",
                )
                projection = (
                    "CASE WHEN json_type(payload_json)='object' THEN json_object(" + ",".join(
                        f"'{field}'," + (
                            "CASE WHEN json_type(payload_json,'$.source_claim_ids') IS NULL "
                            "THEN json('[]') ELSE json_extract(payload_json,'$.source_claim_ids') END"
                            if field == "source_claim_ids"
                            else f"json_extract(payload_json,'$.{field}')"
                        ) for field in fields
                    ) + ") ELSE payload_json END AS payload_json"
                )
                columns = columns.replace("payload_json", projection)
            filter_sql = ""
            params = (scope.tenant_id, scope.namespace)
            if identities is not None:
                filter_sql = " AND id IN (" + ",".join("?" for _ in identities) + ")"
                params += tuple(identities)
            originals = connection.execute(
                "SELECT id, partition_key, tenant_id, namespace, user_id, agent_id, "
                f"workspace_id, session_id{columns} FROM {table} WHERE tenant_id=? AND namespace=?"
                + filter_sql, params,
            ).fetchall()
            for original in originals:
                row = dict(original, table="feedback" if table == "evolution_records" else table)
                for field in ("payload", "provenance"):
                    row[field] = json.loads(row.pop(field + "_json", "{}"))
                rows.append(row)
        return rows

    def _live_artifact_rows(self, connection, scope, rows):
        candidates = [dict(
            row, table="artifacts", payload=json.loads(row["payload_json"]),
            provenance=json.loads(row["provenance_json"]),
        ) for row in rows]
        validity = self._artifact_validity(connection, scope, candidates)
        return [row for row, candidate in zip(rows, candidates, strict=True)
                if validity.accepts(candidate)]

    def _artifact_validity(self, connection, scope, candidates):
        now = utc_now()
        graph = []
        pending = {row["id"] for row in candidates}
        for row in candidates:
            pending.update(dependency_ids(row))
        seen = set()
        while pending:
            batch = set(sorted(pending)[:256])
            pending.difference_update(batch)
            seen.update(batch)
            rows = self._artifact_dependency_rows(connection, scope, batch, tombstones=True)
            graph.extend(rows)
            for row in rows:
                pending.update(dependency_ids(row) - seen)
        graph.extend(candidates)
        current = sqlite_current_claim_ids(
            connection, graph, valid_at=now, known_at=now
        )
        return ArtifactValidity(graph, current_claim_ids=current)

    def _validate_artifact_write(self, connection, item):
        payload = asdict(item)
        row = dict(
            **asdict(item.scope), partition_key=item.scope.partition_key(),
            id=item.id, table="artifacts", kind=("block" if isinstance(item, MemoryBlock)
                else "episode" if isinstance(item, Episode) else "procedure"),
            payload=payload, provenance=payload["provenance"], status=str(item.status),
        )
        validity = self._artifact_validity(connection, item.scope, [row])
        if not validity.accepts(row, writing=True):
            raise ValueError(
                "artifact dependencies are missing, inactive, or outside authorized scope"
            )

    def _forget_artifact_dependencies(self, connection, request, claim_ids, rows):
        direct = {(row["table"], row["id"]) for row in rows if (
            row["partition_key"] == request.scope.partition_key()
            and (request.all_in_scope or row["id"] in request.memory_ids)
        )}
        impacted = direct | {("claims", identity) for identity in claim_ids}
        event_ids = {identity for table, identity in direct if table == "events"}
        impacted.update(("claims", row["id"]) for row in rows if (
            row["table"] == "claims"
            and event_ids.intersection(row["provenance"].get("source_event_ids", ()))
        ))
        affected = affected_memory_keys(rows, impacted)
        # Direct rows are handled and counted by the ordinary request below.
        dependent = {identity for table, identity in affected - direct if table == "artifacts"}
        erased = set(direct)
        erased.update(("artifacts", identity) for identity in dependent)
        erased.update(("claims", identity) for identity in claim_ids)
        erased.update(("claims", row["id"]) for row in rows if (
            row["table"] == "claims"
            and event_ids.intersection(row["provenance"].get("source_event_ids", ()))
            and not set(row["provenance"].get("source_event_ids", ())) - event_ids
        ))
        if request.mode == ForgetMode.ERASE:
            connection.executemany(
                "INSERT OR IGNORE INTO memory_tombstones VALUES (?,?,?,?,?,?,?,?,?)",
                ((row["partition_key"], row["id"], row["table"], *(
                    row[field] for field in (
                        "tenant_id", "namespace", "user_id", "agent_id",
                        "workspace_id", "session_id",
                    )
                )) for row in rows if row["table"] in {"events", "claims", "artifacts"}
                 and (row["table"], row["id"]) in erased),
            )
        if dependent:
            marks = ",".join("?" for _ in dependent)
            if request.mode == ForgetMode.ERASE:
                connection.execute(f"DELETE FROM artifacts WHERE id IN ({marks})", tuple(dependent))
            else:
                connection.execute(
                    "UPDATE artifacts SET archived_at=?, status='archived' "
                    f"WHERE id IN ({marks})", (_iso(utc_now()), *dependent),
                )
        for partition in {row["partition_key"] for row in rows if row["table"] == "feedback"}:
            identities = {row["id"] for row in rows if (
                row["table"] == "feedback" and row["partition_key"] == partition
                and ("feedback", row["id"]) in affected
            )}
            if identities:
                self._invalidate_feedback(
                    connection, partition, identities, erase=request.mode == ForgetMode.ERASE,
                    exact=True,
                )
        return len(dependent)

    def _erase_proposals(self, connection, request, claim_ids, rows):
        pending = []
        if request.mode != ForgetMode.ERASE:
            return pending
        event_ids = {row["id"] for row in rows if row["table"] == "events"
                     and row["partition_key"] == request.scope.partition_key()
                     and (request.all_in_scope or row["id"] in request.memory_ids)}
        claim_ids = set(claim_ids) | {row["id"] for row in rows if row["table"] == "claims"
                     and row["partition_key"] == request.scope.partition_key()
                     and (request.all_in_scope or row["id"] in request.memory_ids)}
        # Repeated erasure must also clean pre-upgrade residual proposals after
        # their source or projected Claim row is gone. Only exact-scope targeted
        # tombstones establish authority for cross-scope dependency propagation.
        tombstones = connection.execute(
            "SELECT id,memory_table FROM memory_tombstones WHERE partition_key=? "
            "AND memory_table IN ('events','claims') "
            "AND (? OR id IN (SELECT value FROM json_each(?)))",
            (request.scope.partition_key(), request.all_in_scope, json.dumps(request.memory_ids)),
        ).fetchall()
        event_ids.update(row["id"] for row in tombstones if row["memory_table"] == "events")
        claim_ids.update(row["id"] for row in tombstones if row["memory_table"] == "claims")
        # Keep terminal identity/result metadata, but no proposed text, value or
        # free-form reason. Exact-scope references also cover already missing
        # sources; cross-scope propagation requires a verified deleted source.
        cursor = connection.execute("""SELECT * FROM proposals p
            WHERE tenant_id=? AND namespace=? AND json_extract(payload_json,'$.erased') IS NOT 1
              AND ((partition_key=? AND (? OR id IN (SELECT value FROM json_each(?))
                  OR claim_id IN (SELECT value FROM json_each(?))
                  OR EXISTS (SELECT 1 FROM json_each(p.payload_json,'$.source_event_ids') s
                      JOIN json_each(?) targets ON s.value=targets.value)))
                OR claim_id IN (SELECT value FROM json_each(?))
                OR EXISTS (SELECT 1 FROM json_each(p.payload_json,'$.source_event_ids') s
                    JOIN json_each(?) targets ON s.value=targets.value))""",
            (request.scope.tenant_id, request.scope.namespace, request.scope.partition_key(),
             request.all_in_scope, json.dumps(request.memory_ids), json.dumps(request.memory_ids),
             json.dumps(request.memory_ids), json.dumps(sorted(claim_ids)),
             json.dumps(sorted(event_ids))))
        selected = cursor.fetchall()
        for row in selected:
            connection.execute(
                "UPDATE proposals SET payload_json=?,reason=NULL WHERE id=?",
                (canonical_json({"erased": True}), row["id"]),
            )
        for row in selected:
            # Accepted audit events duplicate proposal.text and appear in claim
            # provenance. Delete them through the normal dependency pipeline,
            # not merely their content, so they cannot keep an erased claim alive.
            audit_ids = tuple(event["id"] for event in connection.execute(
                "SELECT id FROM events WHERE partition_key=? "
                "AND event_type='memory.proposal.accepted' "
                "AND json_extract(metadata_json,'$.proposal_id')=?",
                (row["partition_key"], row["id"]),
            ).fetchall() if not (row["partition_key"] == request.scope.partition_key()
                and (request.all_in_scope or event["id"] in request.memory_ids)))
            if audit_ids:
                pending.append(replace(request, scope=self._scope_from_row(row),
                                       memory_ids=audit_ids, all_in_scope=False))
        return pending

    def _forget_on_connection(self, connection, request, *, replay=False):
        # Drain derived proposal-audit dependencies without recursive calls.
        # Tombstoning each proposal before queueing its audit events also makes
        # cycles/repeated references terminal within this same transaction.
        pending = deque([(request, replay)])
        total = ForgetResult(0, 0, 0, request.mode)
        while pending:
            target, target_replay = pending.popleft()
            result = self._forget_once(connection, target, replay=target_replay,
                                       proposal_deletions=pending)
            total = ForgetResult(
                total.affected_events + result.affected_events,
                total.affected_claims + result.affected_claims,
                total.affected_artifacts + result.affected_artifacts, request.mode,
            )
        return total

    def _forget_once(self, connection, request, *, replay, proposal_deletions):
        from .operations import sqlite_consolidation_outbox, sqlite_derived

        sqlite_consolidation_outbox.forget(connection, request)
        checkpoint = sqlite_derived.admission_checkpoint(connection, request.scope)
        sqlite_derived.forget(connection, request)
        sqlite_retention.forget(connection, request, journal=not replay)
        dependency_rows = self._artifact_dependency_rows(connection, request.scope)
        dependent_claim_ids = self._forget_admission_records(connection, request)
        proposal_deletions.extend((target, True) for target in self._erase_proposals(
            connection, request, dependent_claim_ids, dependency_rows
        ))
        # Primary deletion also changes admitted projections in broader scopes.
        # Translate only actually changed candidates, never the all-in-scope flag.
        affected_scopes = {request.scope}
        for target, identities in sqlite_derived.changed_admission_scopes(
            connection, request.scope, checkpoint
        ):
            if target == request.scope:
                continue
            projected = replace(
                request, scope=target, all_in_scope=False,
                memory_ids=tuple(sorted(set(request.memory_ids).union(identities))),
            )
            sqlite_derived.forget(connection, projected)
            affected_scopes.add(target)
        for target in sorted(affected_scopes, key=lambda value: value.partition_key()):
            sqlite_derived.reconcile_headers(connection, target)
            sqlite_derived.scrub_routes(connection, target)
            if request.all_in_scope or request.memory_ids:
                from .operations import sqlite_refresh_schedule

                sqlite_refresh_schedule.forget(
                    connection, replace(request, scope=target, all_in_scope=True, memory_ids=())
                )
        dependent_artifacts = self._forget_artifact_dependencies(
            connection, request, dependent_claim_ids, dependency_rows
        )

        def finish(result: ForgetResult) -> ForgetResult:
            return self._finish_admission_forget(
                connection, request, dependent_claim_ids,
                replace(result, affected_artifacts=result.affected_artifacts + dependent_artifacts),
            )

        if not request.all_in_scope and not request.memory_ids:
            return finish(ForgetResult(0, 0, 0, request.mode))

        where = "partition_key = ?"
        params = (request.scope.partition_key(),)
        if not request.all_in_scope:
            placeholders = ",".join("?" for _ in request.memory_ids)
            where += f" AND id IN ({placeholders})"
            params += tuple(request.memory_ids)

        event_rows = connection.execute(
            f"SELECT id FROM events WHERE {where}", params
        ).fetchall()
        target_event_ids = tuple(row["id"] for row in event_rows)
        if not target_event_ids:
            counts = {
                table: connection.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE {where}", params
                ).fetchone()[0]
                for table in ("claims", "artifacts")
            }
            if request.mode == ForgetMode.ARCHIVE:
                archived_at = _iso(utc_now())
                connection.execute(
                    f"UPDATE claims SET archived_at = ?, status = ? WHERE {where}",
                    (archived_at, ClaimStatus.ARCHIVED, *params),
                )
                connection.execute(
                    f"UPDATE artifacts SET archived_at = ?, status = ? WHERE {where}",
                    (archived_at, ArtifactStatus.ARCHIVED, *params),
                )
            else:
                connection.execute(f"DELETE FROM artifacts WHERE {where}", params)
                connection.execute(f"DELETE FROM claims WHERE {where}", params)
            return finish(ForgetResult(0, counts["claims"], counts["artifacts"], request.mode))

        target_event_set = set(target_event_ids)
        event_placeholders = ",".join("?" for _ in target_event_ids)
        impacted_claim_ids = {
            row["claim_id"]
            for row in connection.execute(
                "SELECT DISTINCT c.id AS claim_id FROM claims c, "
                "json_each(c.provenance_json, '$.source_event_ids') evidence "
                "WHERE c.tenant_id=? AND c.namespace=? "
                f"AND evidence.value IN ({event_placeholders})",
                (request.scope.tenant_id, request.scope.namespace, *target_event_ids),
            ).fetchall()
        }
        partition_claim_ids = {
            row["id"]
            for row in connection.execute(
                f"SELECT id FROM claims WHERE {where}", params
            ).fetchall()
        }

        claims_to_drop: set[str] = set()
        for claim_id in impacted_claim_ids:
            row = connection.execute(
                "SELECT provenance_json FROM claims WHERE id = ?", (claim_id,)
            ).fetchone()
            if row is None:
                continue
            provenance = _provenance(row["provenance_json"])
            updated_sources = tuple(
                source_id
                for source_id in provenance.source_event_ids
                if source_id not in target_event_set
            )
            if len(updated_sources) == len(provenance.source_event_ids):
                continue
            if not updated_sources:
                claims_to_drop.add(claim_id)
                continue
            scrubbed = [
                source_id
                for source_id in provenance.source_event_ids
                if source_id in target_event_set
            ]
            scrubbed_placeholders = ",".join("?" for _ in scrubbed)
            connection.execute(
                "DELETE FROM claim_sources "
                f"WHERE claim_id = ? AND event_id IN ({scrubbed_placeholders})",
                (claim_id, *scrubbed),
            )
            updated = Provenance(
                source_event_ids=updated_sources,
                extractor=provenance.extractor,
                provider=provenance.provider,
                model=provenance.model,
                prompt_version=provenance.prompt_version,
                source_uri=provenance.source_uri,
                created_at=provenance.created_at,
            )
            connection.execute(
                "UPDATE claims SET provenance_json = ? WHERE id = ?",
                (_provenance_json(updated), claim_id),
            )
            self._sync_claim_source_json(connection, claim_id)
            SQLiteClaimHistory(self).scrub_sources(connection, claim_id, target_event_set)

        counts = {
            table: connection.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {where}", params
            ).fetchone()[0]
            for table in ("events", "claims", "artifacts")
        }
        if claims_to_drop:
            extra_counts = len(claims_to_drop - partition_claim_ids)
            if request.mode == ForgetMode.ARCHIVE:
                archived_at = _iso(utc_now())
                placeholders = ",".join("?" for _ in claims_to_drop)
                connection.execute(
                    "UPDATE claims SET archived_at = ?, status = ? "
                    f"WHERE id IN ({placeholders})",
                    (archived_at, ClaimStatus.ARCHIVED, *tuple(claims_to_drop)),
                )
                connection.execute(
                    f"DELETE FROM claim_sources WHERE claim_id IN ({placeholders})",
                    tuple(claims_to_drop),
                )
            else:
                self._delete_claim_rows(connection, claims_to_drop)
        else:
            extra_counts = 0

        if request.mode == ForgetMode.ARCHIVE:
            archived_at = _iso(utc_now())
            connection.execute(
                f"UPDATE events SET archived_at = ? WHERE {where}",
                (archived_at, *params),
            )
            connection.execute(
                f"UPDATE claims SET archived_at = ?, status = ? WHERE {where}",
                (archived_at, ClaimStatus.ARCHIVED, *params),
            )
            connection.execute(
                f"UPDATE artifacts SET archived_at = ?, status = ? WHERE {where}",
                (archived_at, ArtifactStatus.ARCHIVED, *params),
            )
        else:
            connection.execute(f"DELETE FROM artifacts WHERE {where}", params)
            connection.execute(f"DELETE FROM claims WHERE {where}", params)
            connection.execute(f"DELETE FROM events WHERE {where}", params)

        affected_claims = counts["claims"] + extra_counts
        return finish(ForgetResult(
            affected_events=counts["events"],
            affected_claims=affected_claims,
            affected_artifacts=counts["artifacts"],
            mode=request.mode,
        ))


    def _finish_admission_forget(
        self,
        connection: sqlite3.Connection,
        request: ForgetRequest,
        dependent_claim_ids: set[str],
        result: ForgetResult,
    ) -> ForgetResult:
        extra_claims = 0
        for claim_id in dependent_claim_ids:
            row = connection.execute(
                "SELECT partition_key, archived_at FROM claims WHERE id = ?", (claim_id,)
            ).fetchone()
            if row is None:
                continue
            if request.mode == ForgetMode.ARCHIVE:
                if row["archived_at"] is None:
                    extra_claims += 1
                connection.execute(
                    "UPDATE claims SET archived_at = ?, status = ? WHERE id = ?",
                    (_iso(utc_now()), ClaimStatus.ARCHIVED, claim_id),
                )
            else:
                extra_claims += 1
                self._delete_claim_rows(connection, {claim_id})
        return replace(result, affected_claims=result.affected_claims + extra_claims)

    @staticmethod
    def _invalidate_feedback(
        connection: sqlite3.Connection,
        partition_key: str,
        impacted_ids: set[str],
        *,
        erase: bool,
        all_in_scope: bool = False,
        exact: bool = False,
    ) -> None:
        rows = connection.execute(
            """
            SELECT * FROM evolution_records
            WHERE partition_key = ? AND (? OR invalidated_at IS NULL)
            ORDER BY occurred_at, id
            """,
            (partition_key, erase),
        ).fetchall()
        invalidated = (
            {row["id"] for row in rows}
            if all_in_scope
            else {row["id"] for row in rows if row["id"] in impacted_ids}
        )
        changed = not exact
        while changed:
            changed = False
            known_impacts = impacted_ids | invalidated
            for row in rows:
                if row["id"] in invalidated:
                    continue
                payload = json.loads(row["payload_json"])
                references: set[str] = set()
                for field in (
                    "returned_memory_ids",
                    "memory_ids",
                    "procedure_ids",
                    "source_event_ids",
                ):
                    value = payload.get(field, ())
                    if isinstance(value, (list, tuple)):
                        references.update(map(str, value))
                for field in (
                    "bundle_id",
                    "decision_id",
                    "outcome_id",
                    "evaluation_id",
                ):
                    value = payload.get(field)
                    if value:
                        references.add(str(value))
                if row["parent_id"]:
                    references.add(str(row["parent_id"]))
                if references & known_impacts:
                    invalidated.add(row["id"])
                    changed = True

        invalidated_at = _iso(utc_now())
        for row in rows:
            if row["id"] not in invalidated:
                continue
            if erase:
                payload_json = canonical_json(
                    {
                        "id": row["id"],
                        "record_type": row["record_type"],
                        "redacted": True,
                        "reason": "source_erased",
                    }
                )
                connection.execute(
                    """
                    UPDATE evolution_records
                    SET feedback_status = ?, invalidated_at = ?, payload_json = ?,
                        payload_hash = ?
                    WHERE id = ?
                    """,
                    (
                        FeedbackStatus.INVALIDATED,
                        invalidated_at,
                        payload_json,
                        sha256(payload_json.encode("utf-8")).hexdigest(),
                        row["id"],
                    ),
                )
            else:
                connection.execute(
                    """
                    UPDATE evolution_records
                    SET feedback_status = ?, invalidated_at = ? WHERE id = ?
                    """,
                    (FeedbackStatus.INVALIDATED, invalidated_at, row["id"]),
                )

    def _insert_claim(self, connection: sqlite3.Connection, claim: Claim) -> None:
        connection.execute(
            """
            INSERT INTO claims (
                id, partition_key, tenant_id, namespace, user_id, agent_id,
                workspace_id, session_id, claim_key, value_json, text,
                confidence, importance, status, provenance_json, valid_from,
                valid_to, created_at, version, supersedes, superseded_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                claim.id,
                *_scope_values(claim.scope),
                claim.key,
                canonical_json(claim.value),
                claim.text,
                claim.confidence,
                claim.importance,
                claim.status,
                _provenance_json(claim.provenance),
                _iso(claim.valid_from),
                _iso(claim.valid_to) if claim.valid_to else None,
                _iso(claim.created_at),
                claim.version,
                claim.supersedes,
                claim.superseded_by,
            ),
        )
        SQLiteClaimHistory(self).record(connection, claim)
        for source_event_id in claim.provenance.source_event_ids:
            connection.execute(
                "INSERT OR IGNORE INTO claim_sources (claim_id, event_id) VALUES (?, ?)",
                (claim.id, source_event_id),
            )

    def _insert_artifact(
        self,
        connection: sqlite3.Connection,
        artifact_id: str,
        scope: MemoryScope,
        kind: MemoryKind,
        text: str,
        payload: dict[str, Any],
        status: ArtifactStatus,
        version: int,
        quality: float,
        provenance: Provenance,
        occurred_at: datetime,
    ) -> None:
        payload_json = canonical_json(payload)
        provenance_json = _provenance_json(provenance)
        occurred_at_text = _iso(occurred_at)
        existing = connection.execute(
            """
            SELECT partition_key, kind, text, payload_json, status, version,
                   quality, provenance_json, occurred_at
            FROM artifacts WHERE id = ?
            """,
            (artifact_id,),
        ).fetchone()
        if existing is not None:
            if existing["partition_key"] != scope.partition_key() or existing["kind"] != kind:
                raise ValueError("artifact identity conflicts with an existing artifact")
            unchanged = (
                existing["text"] == text
                and existing["payload_json"] == payload_json
                and existing["status"] == status
                and int(existing["version"]) == version
                and float(existing["quality"]) == quality
                and existing["provenance_json"] == provenance_json
                and existing["occurred_at"] == occurred_at_text
            )
            if unchanged:
                return
            if version != int(existing["version"]) + 1:
                raise ValueError("artifact update must increment version by one")
            connection.execute(
                """
                UPDATE artifacts
                SET text=?, payload_json=?, status=?, version=?, quality=?,
                    provenance_json=?, occurred_at=?, archived_at=NULL
                WHERE id=?
                """,
                (
                    text,
                    payload_json,
                    status,
                    version,
                    quality,
                    provenance_json,
                    occurred_at_text,
                    artifact_id,
                ),
            )
            return
        connection.execute(
            """
            INSERT INTO artifacts (
                id, partition_key, tenant_id, namespace, user_id, agent_id,
                workspace_id, session_id, kind, text, payload_json, status,
                version, quality, provenance_json, occurred_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                artifact_id,
                *_scope_values(scope),
                kind,
                text,
                payload_json,
                status,
                version,
                quality,
                provenance_json,
                occurred_at_text,
            ),
        )

    def _block_from_row(self, row: sqlite3.Row) -> MemoryBlock:
        payload = json.loads(row["payload_json"])
        created_at = _datetime(payload.get("created_at"))
        updated_at = _datetime(payload.get("updated_at"))
        provenance = _provenance(row["provenance_json"])
        return MemoryBlock(
            id=row["id"],
            scope=self._scope_from_row(row),
            title=str(payload["title"]),
            content=str(payload["content"]),
            event_ids=tuple(payload.get("event_ids", provenance.source_event_ids)),
            source_claim_ids=tuple(payload.get("source_claim_ids", ())),
            channel=MemoryChannel(payload.get("channel", MemoryChannel.SEMANTIC)),
            token_budget=int(payload.get("token_budget", 256)),
            status=ArtifactStatus(row["status"]),
            metadata=payload.get("metadata", {}),
            provenance=provenance,
            version=int(row["version"]),
            created_at=created_at or (_datetime(row["occurred_at"]) or utc_now()),
            updated_at=updated_at or (_datetime(row["occurred_at"]) or utc_now()),
        )

    def _insert_evolution_record(
        self,
        connection: sqlite3.Connection,
        record_id: str,
        scope: MemoryScope,
        record_type: str,
        payload: dict[str, Any],
        occurred_at: datetime,
    ) -> None:
        payload_json = canonical_json(payload)
        parent_id = None
        if record_type == "outcome":
            parent_id = payload.get("decision_id")
        elif record_type == "evaluation":
            parent_id = payload.get("outcome_id")
        elif record_type == "reward":
            parent_id = payload.get("evaluation_id") or payload.get("outcome_id")
        connection.execute(
            """
            INSERT INTO evolution_records (
                id, partition_key, tenant_id, namespace, user_id, agent_id,
                workspace_id, session_id, record_type, payload_json, feedback_status,
                parent_id, idempotency_key, payload_hash, corrects_id, expires_at, occurred_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record_id,
                *_scope_values(scope),
                record_type,
                payload_json,
                str(payload.get("feedback_status", FeedbackStatus.ACCEPTED)),
                parent_id,
                payload.get("idempotency_key"),
                sha256(payload_json.encode("utf-8")).hexdigest(),
                payload.get("corrects_id"),
                (
                    _iso(payload["expires_at"])
                    if isinstance(payload.get("expires_at"), datetime)
                    else payload.get("expires_at")
                ),
                _iso(occurred_at),
            ),
        )

    @staticmethod
    def _feedback_from_row(row: sqlite3.Row) -> dict[str, object]:
        return {
            "id": row["id"],
            "partition_key": row["partition_key"],
            "record_type": row["record_type"],
            "payload": json.loads(row["payload_json"]),
            "feedback_status": row["feedback_status"],
            "parent_id": row["parent_id"],
            "idempotency_key": row["idempotency_key"],
            "payload_hash": row["payload_hash"],
            "corrects_id": row["corrects_id"],
            "expires_at": _datetime(row["expires_at"]),
            "invalidated_at": row["invalidated_at"],
        }

    @staticmethod
    def _overlap(query_tokens: set[str], text: str) -> float:
        if not query_tokens:
            return 0.0
        return len(query_tokens & _tokens(text)) / len(query_tokens)

    @staticmethod
    def _visible_scope_clause(scope: MemoryScope) -> tuple[str, tuple[Any, ...]]:
        clauses = ["tenant_id = ?", "namespace = ?"]
        params: list[Any] = [scope.tenant_id, scope.namespace]
        for column, value in (
            ("user_id", scope.user_id),
            ("agent_id", scope.agent_id),
            ("workspace_id", scope.workspace_id),
            ("session_id", scope.session_id),
        ):
            clauses.append(f"({column} IS NULL OR {column} = ?)")
            params.append(value)
        return " AND ".join(clauses), tuple(params)

    @staticmethod
    def _scope_from_row(row: sqlite3.Row) -> MemoryScope:
        return MemoryScope(
            tenant_id=row["tenant_id"],
            namespace=row["namespace"],
            user_id=row["user_id"],
            agent_id=row["agent_id"],
            workspace_id=row["workspace_id"],
            session_id=row["session_id"],
        )

    def _event_from_row(self, row: sqlite3.Row) -> MemoryEvent:
        return MemoryEvent(
            id=row["id"],
            scope=self._scope_from_row(row),
            event_type=row["event_type"],
            content=row["content"],
            metadata=json.loads(row["metadata_json"]),
            occurred_at=_datetime(row["occurred_at"]) or utc_now(),
            ingested_at=_datetime(row["ingested_at"]) or utc_now(),
            idempotency_key=row["idempotency_key"],
            actor=row["actor"],
            source_uri=row["source_uri"],
            sensitivity=row["sensitivity"],
            retention_class=row["retention_class"],
            schema_version=row["schema_version"],
            content_hash=row["content_hash"],
        )

    def _claim_from_row(self, row: sqlite3.Row) -> Claim:
        return Claim(
            id=row["id"],
            scope=self._scope_from_row(row),
            key=row["claim_key"],
            value=json.loads(row["value_json"]),
            text=row["text"],
            confidence=row["confidence"],
            importance=row["importance"],
            status=ClaimStatus(row["status"]),
            provenance=_provenance(row["provenance_json"]),
            valid_from=_datetime(row["valid_from"]) or utc_now(),
            valid_to=_datetime(row["valid_to"]),
            created_at=_datetime(row["created_at"]) or utc_now(),
            version=row["version"],
            supersedes=row["supersedes"],
            superseded_by=row["superseded_by"],
        )
