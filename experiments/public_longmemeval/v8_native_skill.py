"""Offline SQLite follow-up trials on host-approved, single-field records.

Measure recovery of an unambiguous cited field after a second native search,
not truth or semantic QA. The host supplies cohort boundaries, explicit
training consent and a revocable revision covering the entire input snapshot.
No gold answers, record bodies or generated answers enter the skill. The
online policy is unchanged. The opt-in joint-order arm is offline only.
"""
from dataclasses import dataclass, replace
from hashlib import sha256
from json import dumps
import zlib

from agent_memory.domain import MemoryKind, MemoryQuery
from agent_memory.evaluation.acceptance import _hash
from agent_memory.evaluation.evidence import _digest, _text
from agent_memory.retrieval.evidence import complete_source_metadata_matches
from agent_memory.retrieval.evidence_research import (
    EvidenceGap, EvidenceRequirement, EvidenceResearchLoop, EvidenceUse,
    QueryContract, ReaderAssessment, ResearchLimits, evidence_records,
)
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.fact_lookup import visible_partitions
from agent_memory.retrieval.lossless_packing import LosslessBudget

from .v8_policy_replay import Cohort
from .v8_skill_replay import Observation, Trial


NATIVE = "sqlite/retrieve"
CONTRACT = "sqlite/retrieve_for_contract/fact-v2/json-utf8-256"
FRAMED = "sqlite/retrieve_for_contract/fact-v2/json-deflate-256"
SEGMENTED = "sqlite/retrieve_for_contract/fact-v2/segments-256-total-512"


def _segments(wire):
    """Keep legacy single envelopes. Split longer ones, accounting for headers."""
    if len(wire) <= 256:
        return (wire,)
    # Two numbered parts, one full content digest. The packer may measure
    # oversized candidates but the receiver can never accept them.
    return (b"\x00\x02" + sha256(wire).digest() + wire[:222], b"\x01\x02" + wire[222:])


def _receive(parts, remaining):
    if (type(parts) is not tuple or len(parts) not in (1, 2)
            or any(type(p) is not bytes or not 1 <= len(p) <= 256 for p in parts)
            or sum(map(len, parts)) > min(512, remaining)):
        raise ValueError("invalid segment budget")
    if len(parts) == 1:
        if parts[0][:1] not in (b"[", b"x"):
            raise ValueError("missing segment")
        return parts[0]
    first, second = parts
    wire = first[34:] + second[2:]
    if len(wire) <= 256 or _segments(wire) != parts:
        raise ValueError("missing, mixed or reordered segments")
    return wire


def _wire(query, field, items, *, framed):
    """Lossless per-search envelope for a trusted local decoder, not LLM tokens."""
    payload = [query, field, [(item.id, item.text) for item in items]]
    raw = dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    if not framed:
        return raw
    packed = zlib.compress(raw)
    # JSON always starts with '['. A zlib member starts with its own header,
    # so uncompressed payloads need no extra byte at the 256-byte boundary.
    return packed if len(packed) < len(raw) else raw


@dataclass(frozen=True, slots=True)
class NativeTrace:
    observation: Observation
    trial: Trial | None
    searches: int
    recovered: bool
    calls: int
    wire_bytes: int
    peak_bytes: int
    truncated: bool
    segments: int
    scope_checks: int = 0  # additional SQLite statements, not free searches


def _covers_scope(db, repository, scope, items, *, followup=False):
    """Only whole, already guarded events in a small, event-only SQLite scope.

    Check the source tables rather than the lexical matches. Unseen events
    (including inherited ones) and other kinds preclude a first-turn shortcut.
    After both keys are searched, an omitted assignment can duplicate a checked
    one in the same partition with the same provenance and policy. This is
    current single-field agreement, never a count or historical claim.
    Do not return additional text or IDs of undisclosed records.
    """
    keys = visible_partitions(scope)
    where, params = repository._visible_scope_clause(scope)
    placeholders = ",".join("(?)" for _ in keys)
    ids = tuple(i.id for i in items)
    marks = ",".join("?" for _ in ids)
    assignments = tuple(i.id for i in items if followup and "=" in i.text)
    duplicate = ""
    if assignments:
        # Bound the extra equality work to a small closed collection. A
        # larger inventory cannot establish agreement in this experiment.
        known = ",".join("?" for _ in assignments)
        duplicate = (
            f" AND NOT EXISTS (SELECT 1 FROM events AS k WHERE k.id IN ({known}) "
            "AND k.partition_key=e.partition_key AND k.archived_at IS NULL "
            "AND k.event_type=e.event_type AND k.metadata_json=e.metadata_json "
            "AND k.actor=e.actor AND k.source_uri IS e.source_uri "
            "AND k.sensitivity=e.sensitivity AND k.retention_class=e.retention_class "
            "AND k.schema_version=e.schema_version "
            "AND trim(k.content, ' ')=trim(e.content, ' ') COLLATE BINARY)"
        )
    return not db.execute(
        f"WITH visible(k) AS (VALUES {placeholders}) "
        "SELECT CASE WHEN EXISTS(SELECT 1 FROM events WHERE partition_key IN visible "
        "AND archived_at IS NULL LIMIT 1 OFFSET 32) THEN 1 ELSE "
        "EXISTS(SELECT 1 FROM events AS e WHERE e.partition_key IN visible "
        f"AND e.archived_at IS NULL AND e.id NOT IN ({marks}){duplicate}) "
        "OR EXISTS(SELECT 1 FROM claims WHERE partition_key IN visible) "
        "OR EXISTS(SELECT 1 FROM claim_versions WHERE partition_key IN visible) "
        "OR EXISTS(SELECT 1 FROM admission_records WHERE partition_key IN visible) "
        f"OR EXISTS(SELECT 1 FROM artifacts WHERE {where}) END",
        (*keys, *ids, *assignments, *params),
    ).fetchone()[0]


class _CaptureBackend(SQLiteResearchBackend):
    """Keep evidence only in this run so a negative trial can be rechecked."""

    def _check_snapshot(self, connection, contract, bundles, receipts):
        checked = super()._check_snapshot(connection, contract, bundles, receipts)
        if (self.scope_values is None or not bundles or self.truncated or self.incomplete):
            return checked
        # Inside both the input and final guard transactions. A late insert
        # must invalidate delivery even if the originally cited row is intact.
        items = tuple({i.id: i for b in checked.bundles for i in b.relevant_memories}.values())
        values = self.scope_values(evidence_records(checked.bundles))
        # A plain prefix must consist entirely of assignments. Once both
        # keys have been searched (possibly up front), use the same strict
        # follow-up guard regardless of when the joint action was taken.
        joint = self.expanded or len(bundles) > 1
        expected = sum("=" in i.text for i in items) if joint else len(items)
        complete = False
        if (len(values) == 1 and len(next(iter(values.values()))) == expected
                and not any(b.episodes or b.procedures for b in checked.bundles)
                and all(i.kind == MemoryKind.EVENT and i.text.splitlines() == [i.text]
                        for i in items)):
            self.scope_checks += 1
            complete = _covers_scope(connection, self.repository, contract.query.scope, items,
                                     followup=joint)
        if self.complete and not complete:
            return replace(checked, bundles=())
        self.complete = complete
        return checked

    async def search(self, contract, requirement, route, allowance):
        if self.segmented:
            # The two calls share the original two 256-byte allowances.
            # Reserve space for an empty response and the SQLite query floor.
            cap = 512 - self.wire_bytes
            if not self.bundles or contract.query.text == contract.requirements[0].search_text:
                cap = min(cap, 512 - max(64, len(self.serialize(()))))
            contract = replace(contract, query=replace(contract.query, token_budget=cap))
        batch = await super().search(contract, requirement, route, allowance)
        bundle = batch.bundle
        items = (*bundle.relevant_memories, *bundle.episodes, *bundle.procedures)
        self.truncated |= any(not complete_source_metadata_matches(i) for i in items)
        if bundle.current_state:
            raise ValueError("whole field records required")
        wire = self.serialize(items)
        parts = _segments(wire) if self.segmented else (wire,)
        if self.segmented:
            wire = _receive(parts, 512 - self.wire_bytes)
        self.segments += len(parts)
        measured = sum(map(len, parts))
        if self.framed:
            decoded = wire if wire.startswith(b"[") else zlib.decompress(wire)
            if decoded != self.raw(items):
                raise ValueError("field wire round trip failed")
        if self.reader_budget is not None and (
            bundle.retrieval_metadata.get("packing_final_delivery_recounted") is not True
            or bundle.token_estimate != measured or measured > contract.query.token_budget
        ):
            raise ValueError("contract reader payload mismatch")
        self.wire_bytes += measured
        self.peak_bytes = max(self.peak_bytes, *map(len, parts))
        self.bundles.append(bundle)
        self.incomplete |= bool(batch.partial_reason)
        return batch


def _field_values(records, field):
    values = {}
    for record in records:
        key, sep, value = record.text.partition("=")
        if sep and key.strip() == field and value.strip() and "\n" not in record.text:
            values.setdefault(value.strip(), []).append(record.key)
    return values


def _field_context(scope, field, alias, values, *, truncated, incomplete):
    """An incomplete prefix is not a transferable observation of absence."""
    unknown = truncated or incomplete
    state = None if unknown else _digest(("field-gap/2", scope.tenant_id, scope.namespace,
                                          scope.workspace_id, scope.agent_id, min(len(values), 2)))
    choices = ("stop", "followup") if unknown or not values else ("stop",)
    baseline = "followup" if unknown else "stop"
    if alias is not None:
        if state is not None:
            state = _digest(("alias-route/2", state, field, alias))
        choices = ("canonical", "alias") if unknown or not values else ("stop",)
        baseline = "canonical" if "canonical" in choices else "stop"
    return state, choices, baseline


async def capture_native(memory, cohort, case_id, *, query, field, training_revision=None,
                         one_shot=False, alias=None, prefer_alias=False, joint_lookup=False,
                         verify_full_scope=False, joint_alias_first=False, expand_query=False,
                         recheck_query=False):
    """Freeze the stop-after-one baseline before observing follow-up outcomes.

    A missing training pin selects evaluation only. Interrupted runs are not
    evidence of action failure. A fully executed but fruitless search is.
    With host-approved synonyms and uncertain naming, joint_lookup replaces
    the learned route with one joint lexical follow-up. A single visible
    spelling in round one cannot establish that the other is consistent.
    A bounded retrieval cannot certify global absence of conflicting rows.
    Optional verify_full_scope guards each action independently of the policy.
    It can omit a duplicate joint search only after the SQLite input guard
    confirms a single value across every live source. After two searches,
    require the guarded union to cover the scope too (at most 32 live events,
    allowing matching assignment copies with identical provenance). Top-k agreement alone
    cannot exclude an omitted counterclaim. Recheck at delivery.
    joint_alias_first changes only the search word order, never the schema,
    action set, number of queries, or shared byte budget. An opt-in
    expand_query appends both approved keys to the original request and
    requires a complete scope check at input and delivery. A recheck_query
    control uses the original query rather than the keys for the second pass.
    """
    if type(cohort) is not Cohort or memory.scope.user_id != cohort.user_id:
        raise ValueError("cohort does not own the memory scope")
    if cohort.tool_version not in (NATIVE, CONTRACT, FRAMED, SEGMENTED):
        raise ValueError("unknown SQLite tool implementation")
    if type(one_shot) is not bool or (one_shot and training_revision is not None):
        raise ValueError("single-search reference is evaluation only")
    _text(field, "field")
    if field.strip() != field or "=" in field or "\n" in field:
        raise ValueError("single canonical field required")
    if type(prefer_alias) is not bool or (prefer_alias and alias is None):
        raise ValueError("alias route requires a declared equivalent field")
    if type(joint_lookup) is not bool or (joint_lookup and (
        alias is None or prefer_alias or training_revision is not None or one_shot
    )):
        raise ValueError("joint lookup requires two approved names and evaluation only")
    if alias is not None:
        _text(alias, "host-approved alias")
        if (alias.strip() != alias or alias in (field, query) or query == field
                or "=" in alias or "\n" in alias):
            raise ValueError("distinct single-key followup routes required")
    if training_revision is not None:
        _hash(training_revision, "approved training revision")
    segmented = cohort.tool_version == SEGMENTED
    if (type(verify_full_scope) is not bool
            or (verify_full_scope and not (cohort.tool_version in (FRAMED, SEGMENTED)
                                           and joint_lookup))):
        raise ValueError("verified scope requires protected joint lookup")
    if type(expand_query) is not bool or (expand_query and not verify_full_scope):
        raise ValueError("expansion requires verified joint lookup")
    if type(recheck_query) is not bool or (recheck_query and not expand_query):
        raise ValueError("query recheck requires expansion")
    if (type(joint_alias_first) is not bool
            or (joint_alias_first and not (segmented and joint_lookup))):
        raise ValueError("ordered fields require segmented joint lookup")
    lookup = alias if prefer_alias else field
    if joint_lookup:
        # A single lexical query. No additional retrieval or per-key budget.
        lookup = f"{field} {alias}"
        initial = query.casefold().split()
        if lookup.casefold().split() == initial:
            raise ValueError("joint lookup repeats initial query")
        reverse = f"{alias} {field}"
        if joint_alias_first and reverse.casefold().split() != initial:
            lookup = reverse
        if expand_query:
            _text(query, "original query")
            query, lookup = f"{query} {lookup}", query if recheck_query else lookup
    contract = QueryContract(
        MemoryQuery(memory.scope, query, limit=4, token_budget=512 if segmented else 256,
                    include_current_state=False),
        (EvidenceRequirement("field", lookup),),
        limits=ResearchLimits(max_rounds=1 if one_shot else 2, max_evidence_items=8,
                              max_model_calls=0),
    )
    first = None
    scope = memory.scope

    def visible_values(records):
        values = _field_values(records, field)
        if alias is not None:
            for value, keys in _field_values(records, alias).items():
                values.setdefault(value, []).extend(keys)
        return values

    async def read(c, records, allowance):
        nonlocal first
        values = {} if backend.truncated else visible_values(records)
        if first is None:
            # Exclude random request IDs and future evidence from the visible prefix.
            prefix = _digest(("field-prefix/2", scope, query, field, tuple(r.key for r in records),
                              backend.truncated, backend.incomplete))
            state, choices, baseline = _field_context(
                scope, field, alias, values, truncated=backend.truncated, incomplete=backend.incomplete,
            )
            if alias is not None:
                # Both actions see identical first-search information.
                prefix = _digest((prefix, alias))
            first = Observation(cohort, case_id, prefix, state, choices, baseline)
        # A first-round match alone must not conceal a visible counterclaim.
        # No progress on recheck remains an abstention, never a stale answer.
        if joint_lookup and (len(backend.bundles) == 1 or verify_full_scope) and not backend.complete:
            return ReaderAssessment(gaps=(EvidenceGap("field"),))
        if len(values) == 1:
            keys = next(iter(values.values()))
            return ReaderAssessment("field located", (EvidenceUse("field", tuple(keys)),))
        return ReaderAssessment(gaps=(EvidenceGap("field"),))

    framed = cohort.tool_version in (FRAMED, SEGMENTED)

    schema = field if alias is None else (field, alias)

    def serialize(items):
        return _wire(query, schema, items, framed=framed)

    def measure(state, items):
        if state:
            raise ValueError("unexpected state in field input")
        wire = serialize(items)
        return sum(map(len, _segments(wire))) if segmented else len(wire)

    # Different kernel calls, not a relabelled cohort. The contract path uses
    # question packing plus a post-authorization recount, per search. Bytes
    # describe this experiment's field envelope, not model tokenizer usage.
    codec = "field-json-deflate/1" if framed else "field-json-utf8/1"
    if segmented:
        codec = "field-json-segments/1"
        if measure((), ()) > 256:
            raise ValueError("field envelope overhead exceeds reserved budget")
    budget = None if cohort.tool_version == NATIVE else LosslessBudget(measure, codec)
    backend = _CaptureBackend.from_memory(memory, reader_budget=budget)
    backend.scope_values = visible_values if verify_full_scope else None
    backend.complete, backend.scope_checks = False, 0
    backend.expanded = expand_query
    backend.framed, backend.serialize = framed, serialize
    backend.segmented, backend.segments = segmented, 0
    backend.raw = lambda items: _wire(query, schema, items, framed=False)
    backend.wire_bytes, backend.peak_bytes = 0, 0
    backend.bundles, backend.incomplete, backend.truncated = [], False, False
    result = await EvidenceResearchLoop(backend, read, reader_model_calls=0).answer(contract)
    searches = sum(e.stage == "retrieve_native" and e.outcome == "completed" for e in result.events)
    stopped = result.reason in ("no_new_evidence", "round_budget_exhausted")
    if first is None or result.model_calls or backend.incomplete or (
        result.status != "answered" and not stopped
    ):
        raise ValueError("incomplete native trace: " + result.reason)
    recovered = result.status == "answered" and len(visible_values(result.evidence)) == 1
    if backend.truncated and training_revision is not None:
        raise ValueError("partial field cannot train a policy")
    trial = None
    action = "followup" if alias is None else ("alias" if prefer_alias else "canonical")
    if training_revision is not None and searches == 2 and action in first.allowed_actions:
        if not recovered:
            # Unsuccessful research skips the runtime delivery guard. Before
            # learning a veto, perform one separate offline SQLite audit.
            bundles = tuple(backend.bundles)
            checked = await backend.finalize(contract, bundles, (), None)
            if checked is None or evidence_records(checked.bundles) != evidence_records(bundles):
                raise ValueError("stale negative trial")
        trial = Trial(replace(first, baseline=action), training_revision, recovered,
                      _digest(("sqlite-field-followup/2", cohort.tool_version, action)))
    return NativeTrace(first, trial, searches, recovered, result.calls, backend.wire_bytes,
                       backend.peak_bytes, backend.truncated, backend.segments,
                       backend.scope_checks)


async def replay_transfer(memory, cohort, case_id, *, query, field, skill,
                          enabled_sha256, authorized):
    """Offline paired re-executions on a host-frozen SQLite snapshot.

    Bind the action before running either two-search policy. Costs are
    independent per arm, including each arm's own first search. The caller
    must also budget the sum of every arm for the experiment itself.
    Segmented replay includes an additional deterministic deduplication arm.
    """
    from .v8_skill_replay import Skill

    if (type(cohort) is not Cohort or cohort.tool_version not in (CONTRACT, FRAMED, SEGMENTED)
            or type(skill) is not Skill or skill.target_tool != cohort.tool_version or not skill.exposures
            or any(c.tool_version != NATIVE for c in skill.exposures)):
        raise ValueError("expected native-to-contract transfer")
    kwargs = dict(case_id=case_id, query=query, field=field)
    single = await capture_native(memory, cohort, one_shot=True, **kwargs)
    action = skill.choose(single.observation, enabled_sha256=enabled_sha256, authorized=authorized)
    # On this frozen backend the second search substitutes field for query.
    # For an exact repeat it cannot gain a larger wire budget.
    # Reject only exact repeat requests; no lexical absence inference.
    if cohort.tool_version in (FRAMED, SEGMENTED) and query == field:
        action = "stop"
    candidate = await capture_native(memory, cohort, one_shot=action == "stop", **kwargs)
    automatic = await capture_native(memory, cohort, **kwargs)
    if not single.observation == candidate.observation == automatic.observation:
        raise ValueError("contract replay prefix changed")
    legacy = await capture_native(memory, replace(cohort, tool_version=NATIVE), **kwargs)
    arms = dict(legacy=legacy, single=single, automatic=automatic, candidate=candidate)
    if cohort.tool_version == SEGMENTED:
        # No learned weights or training information in this comparison arm.
        arms["dedup"] = await capture_native(memory, cohort, one_shot=query == field, **kwargs)
        if arms["dedup"].observation != single.observation:
            raise ValueError("dedup replay prefix changed")
    return arms


async def replay_alias_routes(memory, cohort, case_id, *, query, field, alias,
                              skill, enabled_sha256, authorized, include_joint=False,
                              strong_fallback=False, shadow_actions=None, verify_full_scope=False,
                              learn_joint_order=False):
    """Offline paired replay on a frozen snapshot, with trusted synonymous keys.

    The first search of the canonical arm supplies the decision prefix. Neither
    the outcome nor costs are passed to choose. Every arm pays for its own
    searches. A changed prefix invalidates this comparison. Opt in to the
    fourth, deterministic route before observing any outcomes. This route
    depends only on host-approved equivalent keys, never training records.
    With strong_fallback explicitly enabled, the candidate always executes
    the joint policy independently, even when a learned single-key proposal
    is authorized. A route preference alone cannot discharge the shared
    counterevidence obligation. By default the proposal remains shadow-only.
    With learn_joint_order enabled the only permitted change is placing the
    alias first in the joint follow-up. No proposal, revocation or a repeat
    of the first query falls back to the canonical-first joint control.
    An optional host-owned list records only the proposed action (or None)
    after a successful paired replay. It does not certify the executed order.
    A learned ordering always runs the same deterministic scope checks in
    both joint arms, including when the proposal is disabled or withdrawn.
    The fixed-order ablation can also request them with verify_full_scope.
    The original unguarded comparison remains diagnostic-only.
    This is still an offline experiment, not a production policy.
    """
    from .v8_skill_replay import Skill
    if (type(include_joint) is not bool or type(strong_fallback) is not bool
            or (strong_fallback and not include_joint)
            or type(verify_full_scope) is not bool or (verify_full_scope and not strong_fallback)
            or type(learn_joint_order) is not bool or (learn_joint_order and not strong_fallback)
            or (shadow_actions is not None and
                (not strong_fallback or type(shadow_actions) is not list))
            or type(skill) is not Skill or skill.target_tool != SEGMENTED
            or cohort.tool_version != SEGMENTED or not skill.exposures
            or any(c.tool_version != NATIVE for c in skill.exposures)):
        raise ValueError("native to segmented comparison required")
    options = dict(query=query, field=field, alias=alias)
    joint_options = dict(options, joint_lookup=True,
                         verify_full_scope=verify_full_scope or learn_joint_order)
    canonical = await capture_native(memory, cohort, case_id, **options)
    if strong_fallback:
        proposal = skill.propose(canonical.observation, enabled_sha256=enabled_sha256,
                                 authorized=authorized)
        # A learned route is not proof that the other equivalent field agrees.
        # Keep the independent, same-budget joint check for every candidate.
        learned = await capture_native(
            memory, cohort, case_id, joint_alias_first=learn_joint_order and proposal == "alias",
            **joint_options,
        )
    else:
        action = skill.choose(canonical.observation, enabled_sha256=enabled_sha256,
                              authorized=authorized)
        learned = await capture_native(memory, cohort, case_id, prefer_alias=action == "alias", **options)
    alternate = await capture_native(memory, cohort, case_id, prefer_alias=True, **options)
    if not canonical.observation == learned.observation == alternate.observation:
        raise ValueError("alias experiment prefix drift")
    if include_joint:
        joint = await capture_native(memory, cohort, case_id, **joint_options)
        if joint.observation != canonical.observation:
            raise ValueError("joint experiment prefix drift")
        if shadow_actions is not None:
            shadow_actions.append(proposal)
        return canonical, alternate, learned, joint
    return canonical, alternate, learned


def _timing_observation(memory, cohort, case_id, query, field, alias, action):
    """Decide before any search. Bind the approved schema, never a result."""
    scope = memory.scope
    prefix = _digest(("joint-prefix/1", scope, query, field, alias))
    state = _digest(("joint-timing/1", scope.tenant_id, scope.namespace,
                     scope.workspace_id, scope.agent_id, field, alias))
    return Observation(cohort, case_id, prefix, state, ("defer", "expand"), action)


async def timing_trial(memory, cohort, case_id, *, query, field, alias, revision):
    """Pair real guarded FRAMED calls on a host-frozen, consented snapshot.

    Partial input aborts the trial. Lost support or lack of strict search,
    runtime-call and byte savings veto the action. No answer labels enter distillation.
    """
    if type(cohort) is not Cohort or cohort.tool_version != FRAMED:
        raise ValueError("framed source required")
    _hash(revision, "training revision")
    obs = _timing_observation(memory, cohort, case_id, query, field, alias, "expand")
    opts = dict(query=query, field=field, alias=alias, joint_lookup=True, verify_full_scope=True)
    late = await capture_native(memory, cohort, case_id, **opts)
    early = await capture_native(memory, cohort, case_id, expand_query=True, recheck_query=True,
                                 **opts)
    if early.truncated or late.truncated:
        raise ValueError("partial timing trial")
    saved = (early.recovered and late.recovered and early.searches < late.searches
             and early.calls < late.calls and early.wire_bytes < late.wire_bytes
             and early.scope_checks <= late.scope_checks)
    return Trial(obs, revision, saved, _digest(("joint-timing/1", late, early)))


async def transfer_timing(memory, cohort, case_id, *, query, field, alias,
                          skill, enabled_sha256, authorized):
    """Execute one protected action. Unknown or withdrawn rules use deferred joint lookup."""
    from .v8_skill_replay import Skill
    if (type(cohort) is not Cohort or cohort.tool_version != SEGMENTED or type(skill) is not Skill
            or skill.target_tool != SEGMENTED or not skill.exposures
            or any(c.tool_version != FRAMED for c in skill.exposures)):
        raise ValueError("framed to segmented timing transfer required")
    obs = _timing_observation(memory, cohort, case_id, query, field, alias, "defer")
    action = skill.choose(obs, enabled_sha256=enabled_sha256, authorized=authorized)
    result = await capture_native(memory, cohort, case_id, query=query, field=field, alias=alias,
                                  joint_lookup=True, verify_full_scope=True,
                                  expand_query=action == "expand", recheck_query=action == "expand")
    return action, result
