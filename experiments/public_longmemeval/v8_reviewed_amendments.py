"""Compile host-reviewed current evidence into atomic #71 premises.

A host reviews the *whole* turn, including qualifications, dependencies and
counterclaims, in the same scope. Missing review stays mandatory. A fact's
business date does not authorize historical access or establish known time.
This compiler neither infers truth nor grants read permission.
"""
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256

from agent_memory.domain import MemoryBundle, MemoryKind, MemoryScope
from agent_memory.retrieval.delivery_guard import delivery_evidence_key, require_validated_delivery
from agent_memory.retrieval.evidence_research_contracts import FinalizedEvidence
from agent_memory.retrieval.evidence import SourceEvidence, SourceSpan, complete_source_metadata_matches


def _instant(t):
    if type(t) is not datetime or t.utcoffset() is None:
        raise ValueError("timezone required")
    # Local wall-clock order can reverse during a daylight-saving fold.
    return t.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class Field:
    subject: str
    attribute: str

    def __post_init__(self):
        for s in (self.subject, self.attribute):
            if type(s) is not str or not s or s.strip() != s or len(s) > 128:
                raise ValueError("canonical host identifiers required")


class MissingReviewedField(ValueError):
    """Validated inventory lacks reviewed support for requested field/time pairs.

    This is not proof of absence. Only host-requested fields and normalized
    business instants are exposed; the caller must authorize any new lookup.
    Other validation failures must not be interpreted as a search gap.
    """

    def __init__(self, gaps: tuple[tuple[Field, datetime], ...]):
        super().__init__("missing reviewed field")
        self.gaps = gaps


@dataclass(frozen=True, slots=True)
class Claim:
    field: Field
    start: datetime | None = None
    end: datetime | None = None
    # Optional host binding. Include all qualifiers, prior versions,
    # counterclaims and shared context necessary to read this claim.
    fragments: tuple[SourceEvidence, ...] = ()

    def __post_init__(self):
        if type(self.field) is not Field:
            raise ValueError("typed field required")
        if (type(self.fragments) is not tuple or len(self.fragments) > 16
                or any(type(f) is not SourceEvidence for f in self.fragments)
                or len(set(self.fragments)) != len(self.fragments)):
            raise ValueError("invalid claim fragments")
        for t in (self.start, self.end):
            if t is not None:
                _instant(t)
        if self.start and self.end and _instant(self.start) >= _instant(self.end):
            raise ValueError("empty validity interval")

    def active(self, at):
        when = _instant(at)
        return ((self.start is None or _instant(self.start) <= when)
                and (self.end is None or when < _instant(self.end)))


@dataclass(frozen=True, slots=True)
class Review:
    scope: MemoryScope
    source: SourceEvidence
    claims: tuple[Claim, ...]
    dependencies: tuple[SourceEvidence, ...] = ()
    # Explicit trusted whole-turn review: these fragments jointly retain every
    # reviewed claim, qualification, counterclaim and dependency needed from
    # this source. Inferred/unknown reviews leave this empty (whole turn).
    fragments: tuple[SourceEvidence, ...] = ()

    def __post_init__(self):
        if type(self.source) is not SourceEvidence or not self.source.revision:
            raise ValueError("source revision required")
        for group, kind in ((self.claims, Claim), (self.dependencies, SourceEvidence)):
            if type(group) is not tuple or len(group) > 16 or any(type(c) is not kind for c in group):
                raise ValueError("invalid review")
        if (type(self.fragments) is not tuple or len(self.fragments) > 16
                or any(type(f) is not SourceEvidence for f in self.fragments)):
            raise ValueError("invalid reviewed fragments")
        if self.fragments:
            if self.source.span.start != 0 or self.source.span.end != self.source.source_chars:
                raise ValueError("whole-source review required for fragments")
            ordered = sorted(self.fragments, key=lambda f: (f.span.start, f.span.end))
            if any((f.source_id, f.revision, f.source_chars) != (
                    self.source.source_id, self.source.revision, self.source.source_chars)
                    or not self.source.span.contains(f.span) for f in ordered):
                raise ValueError("fragment outside reviewed source revision")
            if any(a.span.end > b.span.start for a, b in zip(ordered, ordered[1:])):
                raise ValueError("overlapping reviewed fragments")
        if not self.claims:
            raise ValueError("omit incomplete reviews, do not assert irrelevance")
        if self.field_bound:
            if (not all(c.fragments for c in self.claims)
                    or {f for c in self.claims for f in c.fragments} != set(self.fragments)):
                raise ValueError("claim bindings must cover the entire reviewed inventory")

    @property
    def field_bound(self):
        return any(c.fragments for c in self.claims)

    def _required(self, fields, *, dependency):
        # Source-level dependencies have no field boundary. Do not narrow
        # those turns. Shared fragments are emitted once in inventory order.
        if dependency or not self.field_bound:
            return self.fragments or (self.source,)
        # Retain all versions of the requested fields in this source,
        # even when just one claim overlaps the requested interval.
        needed = {f for c in self.claims if c.field in fields for f in c.fragments}
        return tuple(f for f in self.fragments if f in needed)


def _whole_source(m):
    if (m.kind is not MemoryKind.EVENT or m.metadata.get("excerpt") or m.metadata.get("context_only")
            or not complete_source_metadata_matches(m)
            or tuple(m.metadata.get("source_event_ids", ())) != (m.id,)):
        raise ValueError("whole authorized events required")
    return SourceEvidence(m.id, sha256(m.text.encode()).hexdigest(), len(m.text),
                          SourceSpan(0, len(m.text)))


def _reviewed_bundles(bundle):
    """Use only the original bundle(s) from one trusted input guard.

    FinalizedEvidence is a host callback result, not a portable authorization
    token. The caller must pass the fresh result from the same research wave;
    never assemble it from prior reads or accept it from a model.
    """
    if type(bundle) is FinalizedEvidence:
        bundles = bundle.bundles
        if (type(bundles) is not tuple or not 1 <= len(bundles) <= 16
                or bundle.valid_receipts != ()
                or any(type(b) is not MemoryBundle for b in bundles)):
            raise ValueError("invalid guarded reviewed inventory")
        if any(b.current_state or b.episodes or b.procedures for b in bundles):
            raise ValueError("whole-event research inventory required")
    else:
        bundles = (bundle,)
    for b in bundles:
        require_validated_delivery(b)
    return bundles


def _reviewed_whole_sources(bundles):
    # Repeated identical records across waves are one source. Never silently
    # choose a newer body, provenance or time for a repeated public ID.
    whole = {}
    identities = {}
    for bundle in bundles:
        items = bundle.relevant_memories
        if len(items) > 16 or len({m.id for m in items}) != len(items):
            raise ValueError("empty, ambiguous or unbounded candidate set")
        for item in items:
            source = _whole_source(item)
            key = delivery_evidence_key(item)
            if key is None:
                raise ValueError("unbound reviewed source")
            identity = (source, key, item.occurred_at)
            if item.id in identities and identities[item.id] != identity:
                raise ValueError("conflicting repeated reviewed source")
            whole.setdefault(item.id, source)
            identities[item.id] = identity
            if len(whole) > 16:
                raise ValueError("empty, ambiguous or unbounded candidate set")
    if not whole:
        raise ValueError("empty, ambiguous or unbounded candidate set")
    return list(whole.values())


def compile_premises(bundle, *, scope, fields, at, reviews, compare_from=None, required=()):
    """Bind reviewed evidence for one instant or two ordered business instants.

    Comparison needs dated support per field at both endpoints. Keep undated
    and intervening claims as context, including contradicting versions.
    This binds inputs only, not the truth or direction of a Reader answer.
    """
    bundles = _reviewed_bundles(bundle)
    at = _instant(at)
    if compare_from is not None:
        compare_from = _instant(compare_from)
        if compare_from >= at:
            raise ValueError("comparison requires strictly ordered instants")
    if type(scope) is not MemoryScope:
        raise ValueError("wrong scope")
    if (type(fields) is not tuple or not 1 <= len(fields) <= 16
            or any(type(f) is not Field for f in fields) or len(set(fields)) != len(fields)):
        raise ValueError("invalid target")
    if type(reviews) is not tuple or len(reviews) > 16 or any(type(r) is not Review for r in reviews):
        raise ValueError("invalid inventory")
    if any(type(r.scope) is not MemoryScope or r.scope != scope for r in reviews):
        raise ValueError("foreign review")
    whole = _reviewed_whole_sources(bundles)
    index = {r.source:r for r in reviews}
    if (len(index) != len(reviews) or not set(index) <= set(whole)
            or any(not set(r.dependencies) <= set(whole) for r in reviews)):
        raise ValueError("missing, changed or duplicate evidence")
    # Additional host locks are request-local obligations, independent of
    # field ranking. A partial review cannot weaken them, even on fallback.
    if (type(required) is not tuple or len(required) > 16
            or any(type(r) is not SourceEvidence for r in required)
            or len(set(required)) != len(required)):
        raise ValueError("invalid required intervals")
    by_id = {r.source_id: r for r in whole}
    protect, locked_fields = set(), {}
    for lock in required:
        source = by_id.get(lock.source_id)
        if (source is None or lock.revision != source.revision
                or lock.source_chars != source.source_chars or not source.span.contains(lock.span)):
            raise ValueError("missing or stale required interval")
        review = index.get(source)
        if not review or lock == source or lock not in review.fragments:
            # Unknown gaps and whole-source locks require the whole source.
            protect.add(source)
            continue
        # Preserve sibling qualifiers and alternate versions in this review.
        extra = locked_fields.setdefault(source, set())
        extra.update(c.field for c in review.claims if lock in c.fragments)
    keep = (set(whole) - set(index)) | protect | set(locked_fields)
    covered = set()
    endpoints = (at,) if compare_from is None else (compare_from, at)
    for ref, review in index.items():
        for claim in review.claims:
            if claim.field not in fields:
                continue
            if ((claim.end is not None and _instant(claim.end) <= endpoints[0])
                    or (claim.start is not None and _instant(claim.start) > at)):
                continue
            keep.add(ref)
            if compare_from is not None and claim.start is None and claim.end is None:
                continue
            covered.update((claim.field, t) for t in endpoints if claim.active(t))
    gaps = tuple((field, t) for field in fields for t in endpoints if (field, t) not in covered)
    if gaps:
        raise MissingReviewedField(gaps)
    pending = list(keep)
    while pending:
        ref = pending.pop()
        if ref not in index:
            # Its dependencies are unknown too. Retain the original pool.
            keep = set(whole)
            break
        for dep in index[ref].dependencies:
            if dep not in keep:
                keep.add(dep)
                pending.append(dep)
    # An unreviewed candidate can have unknown dependencies on arbitrary text.
    # In that case preserve all original whole turns, not even reviewed slices.
    if len(index) != len(whole):
        return ((tuple(whole),),)
    dependencies = {dep for ref in keep for dep in index[ref].dependencies}
    def intervals(ref):
        if ref in protect:
            return (ref,)
        wanted = set(fields).union(locked_fields.get(ref, ()))
        return index[ref]._required(wanted, dependency=ref in dependencies)

    selected = tuple(fragment for ref in whole if ref in keep for fragment in intervals(ref))
    if any(not any(ref.source_id == lock.source_id and ref.span.contains(lock.span)
                   for ref in selected) for lock in required):
        raise ValueError("required interval omitted")
    if not 1 <= len(selected) <= 16:
        raise ValueError("reviewed fragment inventory exceeds premise limit")
    return ((selected,),)



def prepare_reviewed_research(bundle, *, contract, contract_fingerprint, bindings,
                              fields, at, reviews, assessment=None, compare_from=None,
                              required=()):
    """Opt-in host bridge to the existing research ReaderAssessment.

    The host supplies request-local field/instant -> fact requirement bindings
    and independently assessed supports on this same authorized bundle. This
    helper never invents support, search text, scope or a delivery decision.
    A complete compile returns (premises, None); a validated gap returns
    (None, partial_assessment). Ordinary compiler failures propagate unchanged.
    The existing research loop must still enforce authorization, actual
    Reader input budget, route scheduling and final delivery validation.
    """
    from agent_memory.retrieval.evidence_research import evidence_records
    from agent_memory.retrieval.evidence_research_contracts import (
        EvidenceGap, QueryContract, ReaderAssessment,
    )

    if (type(contract) is not QueryContract
            or contract.fingerprint != contract_fingerprint
            or contract.registered_question is not None
            or any(r.kind not in ("fact", "temporal") for r in contract.requirements)):
        raise ValueError("reviewed research contract mismatch")
    try:
        premises = compile_premises(
            bundle, scope=contract.query.scope, fields=fields, at=at,
            reviews=reviews, compare_from=compare_from, required=required,
        )
    except MissingReviewedField as missing:
        premises = None
        gaps = missing.gaps

    # The same contract bindings must hold on every wave, including the
    # successful one. A complete inventory must not bypass host validation.
    endpoints = (_instant(at),) if compare_from is None else (
        _instant(compare_from), _instant(at))
    expected = {(field, t) for field in fields for t in endpoints}
    requirements = {r.id: r for r in contract.requirements}
    if type(bindings) is not tuple or len(bindings) != len(expected):
        raise ValueError("complete host endpoint bindings required")
    mapped = {}
    used_ids = set()
    for row in bindings:
        if type(row) is not tuple or len(row) != 3:
            raise ValueError("invalid host endpoint binding")
        field, when, req_id = row
        if type(field) is not Field or type(req_id) is not str:
            raise ValueError("invalid host endpoint binding")
        coord = (field, _instant(when))
        req = requirements.get(req_id)
        if (coord not in expected or coord in mapped or req_id in used_ids
                or req is None or req.kind != "fact"
                or any(route not in ("native", "semantic") for route in req.allowed_routes)):
            raise ValueError("invalid host endpoint binding")
        mapped[coord] = req_id
        used_ids.add(req_id)

    if premises is not None:
        return premises, None

    if type(assessment) is not ReaderAssessment or assessment.gaps:
        raise ValueError("independent partial assessment required")
    keys = {record.key for record in evidence_records(_reviewed_bundles(bundle))}
    support_ids = set()
    for support in assessment.supports:
        if (support.requirement_id not in requirements
                or support.requirement_id in support_ids
                or not support.evidence_keys
                or not set(support.evidence_keys) <= keys):
            raise ValueError("invalid independent support")
        support_ids.add(support.requirement_id)

    missing_ids = {mapped[coord] for coord in gaps}
    if missing_ids & support_ids or not (used_ids - missing_ids) <= support_ids:
        raise ValueError("partial support disagrees with reviewed endpoints")
    proposed = tuple(
        EvidenceGap(mapped[coord], requirements[mapped[coord]].allowed_routes[0])
        for coord in gaps
    )
    # Do not publish a partial answer. Keep actual invocation accounting.
    return None, replace(assessment, answer="", gaps=proposed)



def assess_reviewed_research(finalized, records, *, contract, contract_fingerprint,
                             bindings, fields, at, reviews, supports, required,
                             reader, count_tokens, propose, compare_from=None,
                             input_budget=256):
    """Trusted, model-free host callback for a single guarded research wave.

    Both compilation and selection use the fresh FinalizedEvidence that the
    native loop supplied alongside these records. Only a deterministic local
    proposal function sees the complete counted Qwen input. It must cite every
    retained interval, including qualifications sharing a source. The loop
    must still reauthorize every supporting record before releasing an answer.
    """
    from agent_memory.retrieval.evidence_research import ReaderAssessment, evidence_records
    from agent_memory.retrieval.minimum_evidence import minimum_finalized_evidence
    from .v8_source_bound_reader import QwenChatSourceBoundGroupedReader

    if (type(finalized) is not FinalizedEvidence
            or evidence_records(_reviewed_bundles(finalized)) != records):
        raise ValueError("current guarded research records required")
    if (type(reader) is not QwenChatSourceBoundGroupedReader
            or not callable(count_tokens) or not callable(propose)
            or type(input_budget) is not int or not 1 <= input_budget <= 256):
        raise ValueError("complete Qwen input and strict budget required")
    assessment = ReaderAssessment(supports=supports)
    premises, partial = prepare_reviewed_research(
        finalized, contract=contract, contract_fingerprint=contract_fingerprint,
        bindings=bindings, fields=fields, at=at, compare_from=compare_from,
        reviews=reviews, required=required, assessment=assessment,
    )
    keys = {record.source_id: record.key for record in records}
    by_requirement = {s.requirement_id: set(s.evidence_keys) for s in supports}
    for field, when, req in bindings:
        if req in by_requirement and not any(
            keys[review.source.source_id] in by_requirement[req]
            and any(claim.field == field and claim.active(when) for claim in review.claims)
            for review in reviews
        ):
            raise ValueError("independent support disagrees with reviewed endpoint")
    if partial is not None:
        return partial

    # The compiler returns one conjunction. Every selected record must
    # appear in the supports that the native loop rechecks before delivery.
    selected = {ref.source_id for ref in premises[0][0]}
    if (len(by_requirement) != len(supports)
            or set(by_requirement) != {req.id for req in contract.requirements}
            or set(by_requirement) != {req for _, _, req in bindings}
            or set().union(*by_requirement.values()) != {keys[sid] for sid in selected}):
        raise ValueError("independent supports must cover exactly the selected sources")

    budget = min(input_budget, contract.query.token_budget)
    rendered = {}

    def count_input(body):
        rendered[body] = reader.render(body)
        return count_tokens(rendered[body])

    packet = minimum_finalized_evidence(
        finalized, contract.query.text, premises, count_input=count_input,
        input_budget=budget, item_limit=contract.limits.max_evidence_items,
    )
    if packet.status != "covered":
        return ReaderAssessment()
    prompt = rendered[packet.prompt]
    measured = count_tokens(prompt)
    if type(measured) is not int or measured != packet.input_tokens or measured > budget:
        raise ValueError("inconsistent complete Reader input count")
    reply = propose(prompt)
    if type(reply) is not str or not reply.strip() or len(reply.encode()) > 8192:
        return ReaderAssessment()
    output_tokens = count_tokens(reply)
    if type(output_tokens) is not int or not 1 <= output_tokens <= contract.limits.reader_output_tokens:
        return ReaderAssessment()
    try:
        proposal = reader._parse_reply(reply, packet.prompt)
    except ValueError:
        return ReaderAssessment()
    ordinals = proposal["evidence"]
    if (not proposal["answer"].strip()
            or sorted(ordinals) != list(range(1, len(packet.citations) + 1))):
        return ReaderAssessment()
    return replace(assessment, answer=proposal["answer"].strip())


async def _reviewed(memory, question, *, fields, at, reader, reviews=None, vocabulary=None,
                    dialogue=None, auto_dialogue=False, speaker_local=False, budget=256,
                    compare_from=None, independent_lines=False, chinese_values=(),
                    required=()):
    """Compile against one request-local snapshot."""
    if not callable(getattr(memory, "_evidence_candidates", None)):
        raise NotImplementedError("requires pinned #71 preview runtime")
    from agent_memory.model_execution import BoundReader
    from agent_memory.retrieval.delivery_guard import snapshot_delivery_bundle
    if type(reader) is not BoundReader or type(budget) is not int or not 1 <= budget <= 256:
        raise ValueError("bound counter and strict budget required")
    if (reviews is None) == (vocabulary is None):
        raise ValueError("choose either reviewed or explicit-change mode")
    if compare_from is not None and reviews is None:
        raise ValueError("comparison requires host-reviewed business times")
    if (type(independent_lines) is not bool or (not independent_lines and chinese_values != ())
            or (independent_lines and (vocabulary is None or dialogue is not None or auto_dialogue))):
        raise ValueError("independent records require vocabulary without dialogue")
    memory._require_initialized()
    if budget > reader.exact_input_budget:
        raise ValueError("budget exceeds reader reservation")
    if type(auto_dialogue) is not bool or (auto_dialogue and (dialogue is not None or vocabulary is None)):
        raise ValueError("automatic dialogue requires vocabulary and no supplied window")
    if type(speaker_local) is not bool or (speaker_local and not auto_dialogue):
        raise ValueError("speaker binding requires automatic dialogue")
    if auto_dialogue:
        from .v8_dialogue_changes import _discover_window
        dialogue = await _discover_window(memory, speaker_local=speaker_local)
    query, bundle, guard = await memory._evidence_candidates(question)
    if dialogue is not None:
        from .v8_dialogue_changes import DialogueWindow
        if (type(dialogue) is not DialogueWindow or vocabulary is None
                or memory._recall_pipeline is not None):
            raise ValueError("native dialogue vocabulary required")
        expanded = dialogue.expand(query)
        retrieve = memory._provider.retrieve_event_candidates
        original_ids = {m.id for m in bundle.relevant_memories}
        bundle = await retrieve(expanded)
        if not original_ids.issubset({m.id for m in bundle.relevant_memories}):
            raise ValueError("dialogue expansion displaced evidence")
    snap = snapshot_delivery_bundle(bundle)
    if vocabulary is not None:
        from .v8_explicit_changes import infer_changes
        reviews = infer_changes(snap, scope=query.scope, vocabulary=vocabulary, dialogue=dialogue,
                                independent_lines=independent_lines, chinese_values=chinese_values)
    premises = compile_premises(snap, scope=query.scope, fields=fields, at=at,
                                reviews=reviews, compare_from=compare_from, required=required)
    if auto_dialogue:
        original_guard = guard

        async def guard(request, original):
            authorized = await original_guard(request, original)
            try:
                unchanged = await _discover_window(memory, speaker_local=speaker_local) == dialogue
            except ValueError:
                unchanged = False
            if not unchanged:
                # Drop the authorized event set; the Reader reports delivery_changed
                # with actual usage even if the change happened during model I/O.
                return replace(authorized, relevant_memories=(), citations=())
            return authorized
    return query, snap, guard, premises, dialogue


async def prepare_reviewed(memory, question, *, reader, budget=256, **review):
    """Preview only. A packet never authorizes a subsequent send."""
    query, snap, guard, premises, window = await _reviewed(memory, question, reader=reader, budget=budget, **review)
    from agent_memory.retrieval.minimum_evidence import EvidencePacket, minimum_evidence, still_available
    result = minimum_evidence(snap, question, premises, count_input=reader.evidence_counter(query, budget),
                              input_budget=budget, item_limit=8)
    if result.citations and not await still_available(guard, query, snap):
        return EvidencePacket("delivery_changed")
    return result


async def answer_reviewed(memory, question, *, reader, budget=256, **review):
    """Opt-in #71 native current-query Reader. No packet reuse.

    Comparisons and packets containing field-bound reviews require citation
    of every retained interval, including the relevant qualifications.
    """
    query, snap, guard, premises, window = await _reviewed(memory, question, reader=reader, budget=budget, **review)
    if getattr(memory, "_recall_pipeline", None) is not None:
        raise ValueError("requires native candidate refresh")
    retrieve = getattr(memory._provider, "retrieve_event_candidates", None)
    if not callable(retrieve):
        raise NotImplementedError("requires native candidate refresh")

    async def current_pool(request, original):
        # A guard over old IDs alone cannot see a newly inserted correction.
        # BoundReader compares these rows and citations before and after I/O.
        fresh = await retrieve(window.expand(request) if window is not None else request)
        require_validated_delivery(fresh)
        if (fresh.relevant_memories != original.relevant_memories
                or fresh.citations != original.citations):
            return fresh
        return await guard(request, original)

    result = await reader.read_evidence(query, snap, premises, guard=current_pool, item_limit=8,
                                        search_limit=1024, input_budget=budget)
    explicit = review.get("reviews") or ()
    packet_sources = {ref.source_id for ref in result.citations}
    strict = bool(review.get("required")) or review.get("independent_lines") or (
        review.get("compare_from") is not None
    ) or any(
        r.field_bound and r.source.source_id in packet_sources for r in explicit
    )
    if (strict and result.status in ("proposed", "answered")
            and set(result.reader_citations) != set(result.citations)):
        # All reviewed fragments in this single alternative are mandatory.
        # Discard an incomplete proposal but preserve the invocation receipt.
        return replace(result, status="abstained", answer=None, citations=(), reader_answer=None,
                       answer_source=None, reader_citations=())
    return result
