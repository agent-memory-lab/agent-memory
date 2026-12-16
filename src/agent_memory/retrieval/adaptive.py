"""Host-only deterministic retrieval planning; no per-query model router.

This facade is opt-in. It does not install itself in AgentMemory, register
QuestionViews, certify retrieved top-k, or turn an empty bundle into absence.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from inspect import iscoroutinefunction
from typing import Any, Literal, Protocol

from ..domain import Claim, MemoryBundle, MemoryQuery, MemoryScope
from ..extensions.loader import LoadedPlugin
from ..extensions.registry import PluginKind
from .bundle import BundleBudget
from .diversity import DiversityBudget
from .entity import EntityIndex, EntityReference, EntityRetrieverPlugin
from .governed import (
    CandidateGovernanceResolver, GovernedRecallPipeline, RecallPipeline,
    validate_candidate_token_budget,
)
from .joint_packing import JointFocus
from .parallel import ParallelRetrieverOrchestrator
from .question_router import QuestionRouter
from .scoped_lexical import ScopeIsolationError


@dataclass(frozen=True, slots=True)
class RetrievalNeeds:
    """Explicit trusted-host needs; never extracted or guessed from query prose.

    Entities normally add a candidate path. hard_entity_filter instead selects
    only that exactly bound path, excluding unbound lexical/dense candidates.
    available preserves the original best-effort configuration. lexical and
    hybrid require dedicated primary plugins and never infer intent from text.
    joint_focus prioritizes intact event matches only on the governed path.
    candidate_token_budget fixes the per-retriever query budget and uses the
    host's configured max_candidates, independently of final packing limits.
    It is a query hint, not a measured I/O or model-cost guarantee.
    """

    entities: tuple[EntityReference, ...] = ()
    temporal: bool = False
    hard_entity_filter: bool = False
    primary: Literal["available", "lexical", "dense", "hybrid"] = "available"
    joint_focus: JointFocus | None = None
    candidate_token_budget: int | None = None

    def __post_init__(self) -> None:
        validate_candidate_token_budget(self.candidate_token_budget)
        if self.joint_focus is not None and type(self.joint_focus) is not JointFocus:
            raise TypeError("joint_focus must be a JointFocus")
        if (
            type(self.entities) is not tuple
            or len(self.entities) > 16
            or any(not isinstance(entity, EntityReference) for entity in self.entities)
        ):
            raise ValueError("entities must contain at most 16 EntityReference values")
        if type(self.temporal) is not bool or type(self.hard_entity_filter) is not bool:
            raise ValueError("temporal and hard_entity_filter must be booleans")
        if self.hard_entity_filter and not self.entities:
            raise ValueError("hard_entity_filter requires explicit entities")
        if self.hard_entity_filter and self.temporal:
            raise ValueError("hard entity and temporal intersection is unsupported")
        if type(self.primary) is not str or self.primary not in ("available", "lexical", "dense", "hybrid"):
            raise ValueError("primary must be available, lexical, dense or hybrid")
        if self.hard_entity_filter and self.primary != "available":
            raise ValueError("hard entity filtering cannot be combined with a primary search")


_DEFAULT_NEEDS = RetrievalNeeds()


class ExplicitEntityRetrieverPlugin(EntityRetrieverPlugin):
    """Native entity plugin bound to an exact, host-validated entity tuple."""

    def __init__(
        self,
        scope: MemoryScope,
        entities: tuple[EntityReference, ...],
        index: EntityIndex,
    ) -> None:
        RetrievalNeeds(entities=entities)
        if not isinstance(scope, MemoryScope) or not entities:
            raise ValueError("an entity binding requires scope and explicit entities")
        self.scope = scope
        self.entities = entities
        super().__init__(self, index)

    async def resolve(self, text: str, scope: MemoryScope) -> tuple[EntityReference, ...]:
        if scope != self.scope:
            raise ScopeIsolationError("entity binding is outside the query scope")
        return self.entities


@dataclass(frozen=True, slots=True)
class RetrievalPlan:
    path: str
    plugin_names: tuple[str, ...]
    candidate_capacity: int
    reasons: tuple[str, ...]
    routing_model_calls: int = 0


@dataclass(frozen=True, slots=True)
class PartialRecallResult:
    bundle: MemoryBundle
    plan: RetrievalPlan
    kind: str = "partial_recall"


@dataclass(frozen=True, slots=True)
class RegisteredQuestionResult:
    """The service response retains its own availability and proof status.

    Routing to a registered question is not itself a successful certification.
    Hosts must inspect the unchanged service response, including incomplete,
    contested, unavailable, or empty-with-certified-domain status.
    """

    response: Mapping[str, Any]
    kind: str = "registered_question"


@dataclass(frozen=True, slots=True)
class QuestionAbstention:
    reason: str
    kind: str = "abstain"
    routing_model_calls: int = 0


class SnapshotProvider(Protocol):
    async def retrieve(self, query: MemoryQuery) -> MemoryBundle: ...


class AdaptiveRetriever:
    """Reuse exact QuestionRouter answers before explicitly partial retrieval.

    With a router, answer() returns the registered response or abstains. It
    never retries an ambiguous, unauthorized, unregistered, parameter-conflicted,
    or unavailable question through general recall. The host can separately
    request retrieve_partial() when exploratory evidence is actually intended.
    """

    def __init__(
        self,
        plugins: Sequence[LoadedPlugin],
        governance: CandidateGovernanceResolver,
        *,
        question_router: QuestionRouter | None = None,
        snapshot_provider: SnapshotProvider | None = None,
        max_candidates: int = 128,
    ) -> None:
        if (
            not isinstance(plugins, Sequence)
            or isinstance(plugins, (str, bytes))
            or len(plugins) > 8
        ):
            raise ValueError("plugins must be a sequence of at most eight loaded retrievers")
        if any(
            not isinstance(plugin, LoadedPlugin) or plugin.manifest.kind is not PluginKind.RETRIEVER
            for plugin in plugins
        ):
            raise ValueError("plugins must be loaded retrievers")
        if len({plugin.manifest.name for plugin in plugins}) != len(plugins):
            raise ValueError("retriever names must be unique")
        if type(max_candidates) is not int or not 16 <= max_candidates <= 256:
            raise ValueError("max_candidates must be between 16 and 256")
        if question_router is not None and not isinstance(question_router, QuestionRouter):
            raise TypeError("question_router must be the registered QuestionRouter")
        self._plugins = tuple(plugins)
        self._governance = governance
        self._router = question_router
        self._snapshot_provider = snapshot_provider
        self._max_candidates = max_candidates

    def as_recall_pipeline(
        self,
        *,
        needs: RetrievalNeeds | None = None,
        select_needs: Callable[[MemoryQuery], RetrievalNeeds] | None = None,
    ) -> RecallPipeline:
        """Bind current-evidence retrieval for AgentMemory.recall and its final guard.

        Use fixed needs or a trusted, pure synchronous host selector without I/O.
        Registered facts and historical queries stay on the provider path.
        Hard constraints cannot be represented on those bypass routes.
        """
        if self._router is not None:
            raise ValueError("a registered question router requires answer()")
        if select_needs is not None:
            if needs is not None:
                raise ValueError("provide either needs or select_needs")
            if (not callable(select_needs) or iscoroutinefunction(select_needs)
                    or iscoroutinefunction(select_needs.__call__)):
                raise TypeError("select_needs must be synchronous")
        fixed = _pipeline_needs(_DEFAULT_NEEDS if needs is None else needs)
        return _AdaptiveRecallPipeline(self, fixed, select_needs)

    def plan(self, query: MemoryQuery, needs: RetrievalNeeds = _DEFAULT_NEEDS) -> RetrievalPlan:
        if not isinstance(query, MemoryQuery) or not isinstance(needs, RetrievalNeeds):
            raise TypeError("query and needs must be validated retrieval values")
        capacity = (
            self._max_candidates if needs.candidate_token_budget is not None else
            min(self._max_candidates, max(16, min(query.limit * 8, query.token_budget // 8)))
        )
        if query.valid_at is not None or query.known_at is not None:
            if needs.candidate_token_budget is not None:
                raise ValueError("historical candidate budget requires a snapshot-aware binding")
            if needs.entities:
                raise ValueError(
                    "historical entity retrieval requires a host snapshot-aware binding"
                )
            return RetrievalPlan("snapshot_provider", (), capacity, ("explicit_temporal_axes",))
        selected: list[LoadedPlugin] = []
        reasons: list[str] = []
        # Native lexical + dense are the primary paths. Unrelated advertised
        # capabilities (including graph traversal) do not enable execution.
        primary = ("lexical.search", "semantic.search")
        if needs.hard_entity_filter:
            primary = ()
        elif needs.primary == "dense":
            primary = ("semantic.search",)
        elif needs.primary == "lexical":
            primary = ("lexical.search",)
        for capability in primary:
            matches = [
                plugin for plugin in self._plugins if capability in plugin.manifest.capabilities
                and (needs.primary == "available" or _dedicated(plugin, capability))
            ]
            if matches:
                plugin = matches[0]
                if plugin not in selected:
                    selected.append(plugin)
            elif needs.primary != "available":
                raise ValueError(f"{needs.primary} requires a dedicated {capability} plugin")
            else:
                reasons.append(capability + "_unavailable")
        if needs.entities:
            matches = [
                plugin
                for plugin in self._plugins
                if isinstance(plugin.instance, ExplicitEntityRetrieverPlugin)
                and plugin.instance.scope == query.scope
                and plugin.instance.entities == needs.entities
                and (needs.primary == "available" or _dedicated(plugin, "entity.search"))
            ]
            if not matches:
                raise ValueError(
                    "no exact host-validated entity binding matches requested entities"
                )
            if matches[0] not in selected:
                selected.append(matches[0])
            reasons.append(
                "hard_entity_only" if needs.hard_entity_filter else "explicit_entity_need"
            )
        if needs.temporal:
            matches = [
                plugin
                for plugin in self._plugins
                if "temporal.bitemporal" in plugin.manifest.capabilities
                and (needs.primary == "available" or _dedicated(plugin, "temporal.bitemporal"))
            ]
            if not matches:
                raise ValueError("no temporal plugin supports the explicit temporal need")
            if matches[0] not in selected:
                selected.append(matches[0])
            reasons.append("explicit_current_temporal_need")
        if not selected:
            raise ValueError("no supported retrieval paths are configured")
        if any(plugin.context.scope != query.scope for plugin in selected):
            raise ScopeIsolationError("retriever context is outside the query scope")
        return RetrievalPlan(
            "governed_candidates",
            tuple(plugin.manifest.name for plugin in selected),
            capacity,
            tuple(reasons),
        )

    async def retrieve_partial(
        self,
        query: MemoryQuery,
        current_state: Sequence[Claim] = (),
        *,
        needs: RetrievalNeeds = _DEFAULT_NEEDS,
    ) -> PartialRecallResult:
        plan = self.plan(query, needs)
        if plan.path == "snapshot_provider":
            if self._snapshot_provider is None:
                raise NotImplementedError("explicit time axes require a snapshot-aware provider")
            # Do not clear, replace, infer or round either temporal input axis.
            bundle = await self._snapshot_provider.retrieve(query)
        else:
            selected = tuple(
                next(plugin for plugin in self._plugins if plugin.manifest.name == name)
                for name in plan.plugin_names
            )
            pipeline = GovernedRecallPipeline(
                selected,
                self._governance,
                orchestrator=ParallelRetrieverOrchestrator(
                    max_candidates=plan.candidate_capacity,
                    max_results=min(100, plan.candidate_capacity),
                ),
                bundle_budget=BundleBudget(max_items=query.limit, max_tokens=query.token_budget),
                diversity_budget=DiversityBudget(max_items=query.limit),
                joint_focus=needs.joint_focus,
                candidate_token_budget=needs.candidate_token_budget,
            )
            # Host state has no authoritative entity-match label. Do not add
            # unbound state alongside a hard-constrained candidate path.
            state = () if needs.hard_entity_filter else current_state
            bundle = await pipeline.retrieve(query, state)
        bundle = replace(
            bundle,
            retrieval_metadata={
                **bundle.retrieval_metadata,
                "coverage": "partial",
                "world_negative": False,
                "adaptive_path": plan.path,
                "adaptive_primary": needs.primary,
                "adaptive_plugins": plan.plugin_names,
                "adaptive_reasons": plan.reasons,
                "adaptive_candidate_capacity": plan.candidate_capacity,
                "adaptive_hard_entity_filter": needs.hard_entity_filter,
                "routing_model_calls": 0,
            },
        )
        return PartialRecallResult(bundle, plan)

    async def answer(
        self,
        query: MemoryQuery,
        *,
        actor: str,
        dedupe_key: str,
        parameters: dict | None = None,
        current_state: Sequence[Claim] = (),
        needs: RetrievalNeeds = _DEFAULT_NEEDS,
        max_steps: int = 1,
    ) -> RegisteredQuestionResult | QuestionAbstention | PartialRecallResult:
        if self._router is None:
            if parameters is not None:
                return QuestionAbstention("question_router_unavailable")
            return await self.retrieve_partial(query, current_state, needs=needs)
        if self._router.service.scope != query.scope:
            raise ScopeIsolationError("question service is outside the query scope")
        route = await self._router.route(query.text, actor=actor, parameters=parameters)
        if route["route"] != "question":
            return QuestionAbstention(route["reason"])
        if (
            query.valid_at is not None
            or query.known_at is not None
            or needs.entities
            or needs.temporal
            or needs.candidate_token_budget is not None
        ):
            # Question parameters are validated by the router, not translated
            # from independent retrieval hints or temporal input fields.
            return QuestionAbstention("question_retrieval_constraints_unsupported")
        response = await self._router.service.answer(
            route["question_id"],
            actor=actor,
            dedupe_key=dedupe_key,
            max_steps=max_steps,
        )
        return RegisteredQuestionResult(response)


def _dedicated(plugin: LoadedPlugin, capability: str) -> bool:
    # Plugin.retrieve has no mode selector. A mixed plugin cannot promise that
    # e.g. lexical-only execution will avoid sending a query to its embedder.
    family = capability.partition(".")[0]
    return all(name.startswith(family + ".") for name in plugin.manifest.capabilities)


def _pipeline_needs(needs: RetrievalNeeds) -> RetrievalNeeds:
    if not isinstance(needs, RetrievalNeeds):
        raise TypeError("recall pipeline requires RetrievalNeeds")
    if needs.hard_entity_filter:
        raise ValueError("hard entity filtering requires retrieve_partial()")
    return needs


@dataclass(frozen=True, slots=True)
class _AdaptiveRecallPipeline:
    """Internal candidate handoff. Only AgentMemory performs final delivery."""

    retriever: AdaptiveRetriever
    needs: RetrievalNeeds
    select_needs: Callable[[MemoryQuery], RetrievalNeeds] | None
    requires_delivery_guard = True

    async def retrieve(self, query: MemoryQuery, current_state: Sequence[Claim]) -> MemoryBundle:
        if query.valid_at is not None or query.known_at is not None:
            raise NotImplementedError("historical recall requires the native provider path")
        needs = self.needs
        if self.select_needs is not None:
            needs = _pipeline_needs(self.select_needs(query))
        result = await self.retriever.retrieve_partial(query, current_state, needs=needs)
        return result.bundle
