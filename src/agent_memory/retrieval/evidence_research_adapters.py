"""Working SQLite, registered-view and independent-vector research adapters.

The census proves completeness only for a host-registered event-type collection
of retained rows. It makes no claim about the world or natural-language truth.
"""

from __future__ import annotations

import asyncio
import hmac
import math
import secrets
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from hashlib import sha256

from ..composition import build_local_kernel
from ..domain import (
    Citation,
    MemoryBundle,
    MemoryCapabilities,
    MemoryChannel,
    MemoryItem,
    MemoryKind,
)
from ..providers import ReciprocalRankFusionReranker
from ..sqlite import SQLiteMemoryRepository
from .evidence_research import EvidenceResearchLoop, evidence_records
from .evidence_research_contracts import (
    CoverageReceipt,
    FinalizedEvidence,
    RetrievalBatch,
    bounded_text,
    digest,
)
from .packing import token_estimate
from .semantic import SemanticVectorSpec
from .sqlite_census_revisions import SQLiteCensusWindow, observe
from .sqlite_delivery_guard import guard_delivery_snapshot
from .vector_math import normalize_l2


def _bundle(items=(), *, request_id=None, metadata=None):
    return MemoryBundle(
        (),
        tuple(items),
        (),
        (),
        tuple(Citation(i.id, (i.id,)) for i in items),
        sum(token_estimate(i.text) for i in items),
        metadata or {"coverage": "partial"},
        MemoryCapabilities(),
        request_id=request_id,
    )


def _item(row, *, score=1.0):
    return MemoryItem(
        row["id"],
        MemoryKind.EVENT,
        row["content"],
        score,
        datetime.fromisoformat(row["occurred_at"]),
        {
            "source_event_ids": (row["id"],),
            "channel": MemoryChannel.SEMANTIC,
            "event_type": row["event_type"],
        },
    )


@dataclass(frozen=True, slots=True)
class SQLiteCensusPolicy:
    domain: str
    event_type: str
    max_rows: int = 100
    window: SQLiteCensusWindow | None = None
    current_revisions: bool = False
    max_scan: int = 4096

    @property
    def restricted(self):
        return self.window is not None or self.current_revisions

    def __post_init__(self):
        bounded_text(self.domain, "census_domain", 128)
        bounded_text(self.event_type, "census_event_type", 128)
        if type(self.max_rows) is not int or not 1 <= self.max_rows <= 100:
            raise ValueError("invalid_census_max_rows")
        if self.window is not None and type(self.window) is not SQLiteCensusWindow:
            raise ValueError("invalid_census_window")
        if type(self.current_revisions) is not bool:
            raise ValueError("invalid_census_revision_policy")
        if type(self.max_scan) is not int or not self.max_rows <= self.max_scan <= 100_000:
            raise ValueError("invalid_census_scan_limit")


class SQLiteResearchBackend:
    supports_history = False  # Raw-event research cannot reconstruct both axes.
    guard_reader_input = True

    def __init__(
        self,
        kernel,
        repository: SQLiteMemoryRepository,
        *,
        census_policies=(),
        semantic_route=None,
        reader_budget=None,
    ):
        if (
            type(repository) is not SQLiteMemoryRepository
            or getattr(kernel, "_repository", None) is not repository
        ):
            raise ValueError("kernel_and_sqlite_repository_must_share_authority")
        if (
            type(getattr(kernel, "_reranker", None)) is not ReciprocalRankFusionReranker
            or kernel.retrieval_options.passage_reranker is not None
        ):
            raise ValueError(
                "research_requires_model_free_native_ranking_use_bounded_semantic_route"
            )
        if (
            type(census_policies) is not tuple
            or len(census_policies) > 16
            or any(type(p) is not SQLiteCensusPolicy for p in census_policies)
            or len({p.domain for p in census_policies}) != len(census_policies)
        ):
            raise ValueError("invalid_census_policies")
        self.kernel, self.repository = kernel, repository
        self.policies = {p.domain: p for p in census_policies}
        self.reader_budget = reader_budget
        self.semantic_route = semantic_route
        self.semantic_model_calls = getattr(semantic_route, "model_calls_per_search", 0)
        if self.semantic_model_calls not in (0, 1):
            raise ValueError("semantic_route_must_be_single_call")
        self._census_keys = None
        self._secret = secrets.token_bytes(32)
        self._authority_id = secrets.token_hex(16)

    @classmethod
    def from_memory(cls, memory, **options):
        """Use an initialized AgentMemory's actual kernel; no parallel store."""
        provider = memory.provider
        repository = getattr(provider, "_repository", None)
        if type(repository) is not SQLiteMemoryRepository:
            raise ValueError("sqlite_agent_memory_required")
        result = cls(provider, repository, **options)
        result.bound_scope = memory.scope
        result._memory_limits = memory.limits
        return result

    async def enable_census_epochs(self, scope):
        """Opt into range invalidation on a scope-bound backend before serving.

        This installs persistent SQLite triggers and registers at most sixteen
        visible partitions per policy. Repeat for each new backend instance.
        """
        from ..domain import MemoryScope
        from .sqlite_census_epochs import register_ranges

        if type(scope) is not MemoryScope or getattr(self, "bound_scope", None) != scope:
            raise ValueError("census_epochs_require_bound_scope")
        if not self.policies:
            raise ValueError("census_epochs_require_policies")
        # Once tracking is requested, a failed or interrupted setup must not
        # silently fall back to issuing versionless receipts.
        self._census_keys = ()
        kinds = tuple(sorted({p.event_type for p in self.policies.values()}))
        async with self.serving_access(scope):
            self._census_keys = await asyncio.to_thread(
                register_ranges, self.repository, scope, kinds,
                revisions=any(p.current_revisions for p in self.policies.values()),
                restricted=any(p.restricted for p in self.policies.values()),
                recovery_generation=self._recovery_generation(),
            )

    async def observe_census_revision(
        self, domain, *, source_id, revision, content, occurred_at, actor,
    ):
        """Append one approved source revision under a registered policy."""
        return await observe(
            self, domain, source_id=source_id, revision=revision,
            content=content, occurred_at=occurred_at, actor=actor,
        )

    def requires_census_route(self, contract):
        for req in contract.requirements:
            if req.coverage_domain is None:
                continue
            policy = self.policies.get(req.coverage_domain)
            if policy is not None and policy.restricted:
                return True
            # A misspelled domain must not expose unrestricted first-wave
            # results before the census reports the missing registration.
            if policy is None and (
                req.allowed_routes == ("census",) or any(p.restricted for p in self.policies.values())
            ):
                return True
        return False

    def _recovery_generation(self):
        from ..operations.sqlite_restore_readiness import SQLiteRestoreReadiness

        gate = self.kernel.restore_readiness
        return gate.recovery_generation if type(gate) is SQLiteRestoreReadiness else None

    async def _check_restore_in_uow(self, uow):
        from ..operations.restore_readiness import native_restore_fence

        return await native_restore_fence(self.repository, uow)

    def serving_access(self, scope):
        return self.kernel.serving_access(scope)

    async def search(self, contract, requirement, route, allowance):
        async with self.serving_access(contract.query.scope):
            return await self._search(contract, requirement, route, allowance)

    async def _search(self, contract, requirement, route, allowance):
        if hasattr(self, "bound_scope") and contract.query.scope != self.bound_scope:
            raise ValueError("research_scope_outside_memory")
        if self.requires_census_route(contract) and (
            route != "census" or len(contract.requirements) != 1
            or requirement != contract.requirements[0] or not self._census_keys
        ):
            return RetrievalBatch(_bundle(), partial_reason="restricted_census_unavailable")
        query = replace(
            contract.query,
            text=requirement.search_text if requirement else contract.query.text,
            request_id=allowance.call_id,
            run_id=contract.query.run_id or contract.query.request_id,
        )
        if query.valid_at is not None or query.known_at is not None:
            return RetrievalBatch(_bundle(), partial_reason="historical_research_unsupported")
        if route in ("semantic", "census") and MemoryChannel.SEMANTIC not in query.channels:
            return RetrievalBatch(_bundle(), partial_reason="semantic_channel_disabled")
        if route == "native":
            if self.reader_budget is not None:
                bundle = await self.kernel.retrieve_for_contract(
                    replace(contract, query=query), reader_budget=self.reader_budget,
                )
                return RetrievalBatch(bundle)
            return RetrievalBatch(await self.kernel.retrieve(query))
        if route == "semantic":
            if self.semantic_route is None:
                return RetrievalBatch(_bundle(), partial_reason="semantic_backend_unavailable")
            bundle = await self.semantic_route.retrieve(query, allowance)
            # Unlike the generic external-candidate fallback, this adapter only
            # accepts evidence that the local source authority can validate.
            return RetrievalBatch(
                await self.repository.guard_retrieval_delivery(query, bundle),
                model_calls=self.semantic_model_calls,
            )
        if route == "census" and requirement is not None:
            return await asyncio.to_thread(self._read_census, contract, requirement)
        return RetrievalBatch(_bundle(), partial_reason="unsupported_research_route")

    def _census(self, connection, contract, requirement):
        policy = self.policies.get(requirement.coverage_domain)
        if policy is None:
            return None, "unregistered_coverage_domain"
        if policy.restricted and not self._census_keys:
            return None, "census_versions_unavailable"
        where, params = self.repository._visible_scope_clause(contract.query.scope)
        # The host selects a closed collection. Pick the current revision
        # independently of time so a correction can move a source out of it.
        if policy.restricted:
            # Bound the set of live source rows examined, including revisions
            # outside the window. Do not certify a truncated collection.
            marks = ",".join("?" for _ in self._census_keys)
            index = "FROM events INDEXED BY research_census_visible_events"
            span = f"partition_key IN ({marks}) AND event_type=? AND archived_at IS NULL"
            arguments = (*self._census_keys, policy.event_type)
            count = connection.execute(
                f"SELECT COUNT(*) FROM (SELECT 1 {index} WHERE {span} LIMIT ?)",
                (*arguments, policy.max_scan + 1),
            ).fetchone()[0]
            if count > policy.max_scan:
                return None, "census_scan_budget_exceeded"
            predicate = f"{index} WHERE {span} AND {where}"
            params = (*arguments, *params)
        else:
            predicate = f"FROM events WHERE {where} AND archived_at IS NULL AND event_type=?"
            params = (*params, policy.event_type)
        if policy.current_revisions:
            # An ordinary event cannot silently drop out of a complete count.
            # Check registration before time filtering, even on an empty result.
            member = (
                "SELECT 1 FROM research_census_revisions h "
                "WHERE h.event_id=events.id AND h.partition_key=events.partition_key "
                "AND h.event_type=events.event_type"
            )
            unknown = connection.execute(
                f"SELECT 1 {predicate} AND NOT EXISTS ({member}) LIMIT 1", params,
            ).fetchone()
            if unknown:
                return None, "unregistered_source_revision"
            predicate += f" AND EXISTS ({member} AND h.is_current=1)"
        if policy.window is not None:
            # Native SQLite writes UTC isoformat(), retaining microseconds.
            predicate += " AND occurred_at >= ? AND occurred_at < ?"
            params += (policy.window.start.isoformat(), policy.window.end.isoformat())
        predicate += " ORDER BY id LIMIT ?"
        params += (policy.max_rows + 1,)
        headers = connection.execute(
            "SELECT id,length(CAST(content AS BLOB)) AS byte_count " + predicate, params,
        ).fetchall()
        if len(headers) > policy.max_rows:
            return None, "census_row_budget_exceeded"
        # Bound bytes before hydrating content, including pathological large rows.
        if (
            len(headers) > contract.limits.max_evidence_items
            or sum(r["byte_count"] for r in headers) > contract.query.token_budget * 4
        ):
            return None, "census_context_budget_exceeded"
        rows = connection.execute(
            "SELECT id,event_type,content,occurred_at " + predicate, params,
        ).fetchall()
        if (
            len(rows) > contract.limits.max_evidence_items
            or sum(token_estimate(r["content"]) for r in rows) > contract.query.token_budget
        ):
            return None, "census_context_budget_exceeded"
        return tuple(dict(r) for r in rows), None

    def _receipt(self, connection, contract, requirement, rows, bundle):
        versions = tuple((r["id"], digest(r)) for r in rows)
        snapshot = (requirement.coverage_domain, versions)
        if self._census_keys is not None:
            from .sqlite_census_epochs import versions as range_versions

            if not self._census_keys or contract.query.scope != self.bound_scope:
                return None
            policy = self.policies[requirement.coverage_domain]
            counters = range_versions(
                connection, self._census_keys, policy.event_type, revisions=policy.current_revisions,
            )
            if counters is None:
                return None
            spec = asdict(policy)
            if not policy.restricted:
                del spec["window"], spec["current_revisions"], spec["max_scan"]
            snapshot = ("sqlite-census/1", spec, counters, versions)
        receipt = CoverageReceipt(
            requirement.id,
            contract.fingerprint,
            requirement.coverage_domain,
            digest(snapshot),
            versions,
            tuple(r.key for r in evidence_records((bundle,))),
            self._authority_id,
            "",
        )
        signature = hmac.new(self._secret, digest(asdict(receipt)).encode(), sha256).hexdigest()
        return replace(receipt, signature=signature)

    def _read_census(self, contract, requirement):
        with self.repository._connection() as connection:
            connection.execute("BEGIN")
            return self._census_snapshot(connection, contract, requirement)

    def _census_snapshot(self, connection, contract, requirement):
        """Use the caller's transaction for native research and durable registration."""
        rows, reason = self._census(connection, contract, requirement)
        if rows is None:
            return RetrievalBatch(_bundle(), partial_reason=reason)
        bundle = _bundle(tuple(_item(r) for r in rows), request_id=contract.query.request_id)
        # Census raw rows pass the same source/admission/delete guard as recall.
        bundle = guard_delivery_snapshot(self.repository, connection, contract.query, bundle)
        if len(bundle.relevant_memories) != len(rows):
            return RetrievalBatch(bundle, partial_reason="census_rows_not_deliverable")
        receipt = self._receipt(connection, contract, requirement, rows, bundle)
        if receipt is None:
            return RetrievalBatch(_bundle(), partial_reason="census_versions_unavailable")
        return RetrievalBatch(bundle, (receipt,))

    async def finalize(self, contract, bundles, receipts, allowance):
        async with self.serving_access(contract.query.scope):
            return await asyncio.to_thread(self._finalize, contract, bundles, receipts)

    def _finalize(self, contract, bundles, receipts):
        with self.repository._connection() as connection:
            connection.execute("BEGIN")
            return self._check_snapshot(connection, contract, bundles, receipts)

    async def finalize_reviewed(self, contract, bundles, receipts, allowance, *,
                                reviewed, catalog, store):
        """Run the final identity and source checks in the same worker boundary."""
        from .sqlite_identity_guard import reviewed_snapshot

        if receipts or (hasattr(self, "bound_scope") and contract.query.scope != self.bound_scope):
            return None

        def check():
            with reviewed_snapshot(
                self.repository, contract, reviewed, catalog, store
            ) as connection:
                if connection is None:
                    return None
                return self._check_snapshot(connection, contract, bundles, receipts)

        async with self.serving_access(contract.query.scope):
            return await asyncio.to_thread(check)

    def _check_snapshot(self, connection, contract, bundles, receipts):
        # The base guard verifies body/version/authority. Research also
        # binds source occurrence coordinates used by host temporal policy.
        def current_time(item):
            if item.kind != MemoryKind.EVENT:
                return True
            row = connection.execute(
                "SELECT occurred_at FROM events WHERE id=?", (item.id,)
            ).fetchone()
            return row is not None and row["occurred_at"] == item.occurred_at.isoformat()

        guarded = []
        for bundle in bundles:
            current = replace(
                bundle,
                relevant_memories=tuple(i for i in bundle.relevant_memories if current_time(i)),
                episodes=tuple(i for i in bundle.episodes if current_time(i)),
                procedures=tuple(i for i in bundle.procedures if current_time(i)),
            )
            guarded.append(
                guard_delivery_snapshot(self.repository, connection, contract.query, current)
            )
        final_keys = {r.key for r in evidence_records(guarded)}
        valid = []
        requirements = {r.id: r for r in contract.requirements}
        for receipt in receipts:
            req = requirements.get(receipt.requirement_id)
            if req is None or req.coverage_domain != receipt.domain:
                continue
            rows, reason = self._census(connection, contract, req)
            if reason is not None:
                continue
            bundle = _bundle(tuple(_item(r) for r in rows))
            expected = self._receipt(connection, contract, req, rows, bundle)
            if expected is None:
                continue
            if (
                hmac.compare_digest(expected.signature, receipt.signature)
                and expected == receipt
                and set(receipt.evidence_keys) <= final_keys
            ):
                valid.append(receipt)
        return FinalizedEvidence(tuple(guarded), tuple(valid))


@dataclass(frozen=True, slots=True)
class VectorSource:
    event_id: str
    text_sha256: str
    vector: tuple[float, ...]


class FrozenQueryVectors:
    """Offline query-vector adapter; production may supply its own bounded embedder.

    This fixture utility makes no claim that supplied vectors were learned or
    achieve semantic quality. The same route accepts externally built vectors.
    """

    model_calls_per_search = 0

    def __init__(self, spec: SemanticVectorSpec, vectors):
        if type(spec) is not SemanticVectorSpec or type(vectors) is not dict or len(vectors) > 256:
            raise ValueError("invalid_frozen_vectors")
        self.spec = spec
        self.vectors = {text: _vector(value, spec.dimension) for text, value in vectors.items()}
        for text in self.vectors:
            bounded_text(text, "vector_query", 4096)

    async def embed_query(self, text, allowance):
        return self.vectors.get(text, (0.0,) * self.spec.dimension)


def _vector(values, dimension):
    if (
        not isinstance(values, (tuple, list))
        or len(values) != dimension
        or any(type(v) not in (int, float) for v in values)
    ):
        raise ValueError("invalid_semantic_vector")
    try:
        vector = tuple(float(value) for value in values)
    except OverflowError:
        raise ValueError("invalid_semantic_vector") from None
    if not all(math.isfinite(value) for value in vector):
        raise ValueError("invalid_semantic_vector")
    return normalize_l2(vector)


class SQLiteVectorResearchRoute:
    """Independent cosine candidates, hydrated and authorized by SQLite.

    There is no lexical gate. Source text hashes invalidate stale embeddings.
    Storage is bounded in memory; this does not require or install a vector DB.
    """

    def __init__(self, repository, embedder, sources: tuple[VectorSource, ...]):
        if (
            type(repository) is not SQLiteMemoryRepository
            or type(embedder.spec) is not SemanticVectorSpec
        ):
            raise ValueError("typed_vector_adapter_required")
        self.repository, self.embedder = repository, embedder
        self.model_calls_per_search = getattr(embedder, "model_calls_per_search", None)
        if self.model_calls_per_search not in (0, 1):
            raise ValueError("bounded_embedder_call_declaration_required")
        self.sources = sources

    @property
    def sources(self) -> tuple[VectorSource, ...]:
        return self._source_snapshot[0]

    @sources.setter
    def sources(self, sources: tuple[VectorSource, ...]) -> None:
        """Validate and publish an immutable source/revision pair as one snapshot."""
        dimension = self.embedder.spec.dimension
        if (
            type(sources) is not tuple
            or len(sources) > 4096
            or any(type(s) is not VectorSource for s in sources)
            or len(sources) * dimension > 1048576
        ):
            raise ValueError("bounded_unique_vector_sources_required")
        for source in sources:
            bounded_text(source.event_id, "vector_source", 128)
            if type(source.text_sha256) is not str or len(source.text_sha256) != 64:
                raise ValueError("source_text_hash_required")
        if len({s.event_id for s in sources}) != len(sources):
            raise ValueError("bounded_unique_vector_sources_required")
        normalized = tuple(
            replace(s, vector=_vector(s.vector, dimension)) for s in sources
        )
        # Compute once per successful publication, not once per query. Do not
        # keep a second permanent reference to a replaced source collection.
        self._source_snapshot = (normalized, digest(normalized))

    async def retrieve(self, query, allowance):
        if query.valid_at is not None or query.known_at is not None:
            raise ValueError("semantic_history_unsupported")
        if MemoryChannel.SEMANTIC not in query.channels:
            return _bundle(request_id=query.request_id)
        vector = _vector(
            await self.embedder.embed_query(query.text, allowance), self.embedder.spec.dimension
        )
        return await asyncio.to_thread(self._retrieve, query, vector)

    def _retrieve(self, query, vector):
        # Rank vectors before loading bodies; unrelated sources need no hydration.
        source_snapshot, index_revision = self._source_snapshot
        sources = {}
        for source in source_snapshot:
            score = sum(a * b for a, b in zip(vector, source.vector, strict=True))
            if score > 0:
                sources[source.event_id] = (source, score)
        scored = []
        where, params = self.repository._visible_scope_clause(query.scope)
        with self.repository._connection() as connection:
            connection.execute("BEGIN")
            # Governed raw sources must not consume the result/context capacity
            # before the final guard removes them. Reuse the admission authority.
            protected = set(self.repository._admission_protected_sources(connection, query.scope))
            ids = tuple(identity for identity in sources if identity not in protected)
            for start in range(0, len(ids), 256):
                batch = ids[start : start + 256]
                marks = ",".join("?" for _ in batch)
                rows = connection.execute(
                    f"SELECT id,event_type,content,occurred_at FROM events WHERE {where} "
                    f"AND archived_at IS NULL AND id IN ({marks}) AND length(content)<=4096",
                    (*params, *batch),
                ).fetchall()
                for row in rows:
                    source, score = sources[row["id"]]
                    if sha256(row["content"].encode()).hexdigest() != source.text_sha256:
                        continue
                    scored.append(_item(row, score=score))
            scored.sort(key=lambda i: (-i.score, i.id))
            selected, used = [], 0
            for item in scored:
                cost = token_estimate(item.text)
                if used + cost > query.token_budget:
                    continue
                selected.append(item)
                used += cost
                if len(selected) >= query.limit:
                    break
            bundle = _bundle(
                tuple(selected),
                request_id=query.request_id,
                metadata={
                    "coverage": "partial",
                    "semantic_candidates": len(scored),
                    "lexical_gate": False,
                    "index_revision": index_revision,
                },
            )
            return guard_delivery_snapshot(self.repository, connection, query, bundle)


class RegisteredQuestionResearchView:
    """Read an already registered QuestionView; never starts refresh/model work."""

    def __init__(self, router):
        self.router = router

    async def read(self, contract, allowance):
        from ..derived.model import DerivedError

        query = contract.query
        if query.scope != self.router.service.scope:
            raise ValueError("registered_view_scope_mismatch")
        if query.valid_at is not None or query.known_at is not None:
            return {"availability_status": "partial", "reason": "view_time_mapping_unsupported"}
        route = await self.router.route(contract.registered_question, actor=contract.actor)
        if route["route"] != "question":
            return {"availability_status": "partial", "reason": route["reason"]}
        try:
            return await self.router.service.read(route["question_id"], actor=contract.actor)
        except DerivedError as error:
            return {"availability_status": "partial", "reason": error.code}


@asynccontextmanager
async def sqlite_research(
    database_path,
    reader,
    *,
    census_policies=(),
    reader_budget=None,
    semantic_factory=None,
    restore_readiness=None,
    planner=None,
    temporal_resolver=None,
    view=None,
    decision_sink=None,
):
    """Ready-to-run local host factory; existing packing defaults stay unchanged."""
    kernel = build_local_kernel(database_path, restore_readiness=restore_readiness)
    try:
        await kernel.initialize()
        repository = kernel._repository
        semantic_route = semantic_factory(repository) if semantic_factory is not None else None
        backend = SQLiteResearchBackend(
            kernel,
            repository,
            census_policies=census_policies,
            reader_budget=reader_budget,
            semantic_route=semantic_route,
        )
        yield EvidenceResearchLoop(
            backend,
            reader,
            planner=planner,
            temporal_resolver=temporal_resolver,
            view=view,
            decision_sink=decision_sink,
        )
    finally:
        close = getattr(kernel, "close", None)
        if close is not None:
            await close()
