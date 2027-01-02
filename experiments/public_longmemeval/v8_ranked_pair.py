"""Public, blind, in-memory raw RAG control for the native reviewed Reader.

The host supplies frozen dense and cross-encoder rankers, full template counting
and authorized, metered transports. This module cannot certify ranker identity,
judge answers, persist predictions, or grant access to private memories. The
same externally charged ranking is used on both arms. No provider is bundled.
"""
import re
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from fractions import Fraction
from hashlib import sha256
from time import perf_counter

from agent_memory.domain import (
    Citation, MemoryBundle, MemoryCapabilities, MemoryItem, MemoryKind, MemoryQuery,
    MemoryScope, canonical_json,
)
from agent_memory.retrieval.evidence_research import EvidenceResearchLoop, evidence_records
from agent_memory.retrieval.evidence_research_contracts import (
    FinalizedEvidence, QueryContract, ResearchResult, RetrievalBatch, digest,
)
from agent_memory.retrieval.evidence_research_reader import (
    PROMPT, BoundedJsonPremiseVerifier, BoundedJsonQuestionPlanner, BoundedJsonResearchReader,
    _reference_view,
)
from agent_memory.retrieval.packing import token_estimate
from agent_memory.retrieval.reviewed_qa import decompose_question

from .public_retrieval import BlindSession, blind_sessions, bm25
from .v8_preflight import PROTOCOL_DIR, _pinned_json, verify_protocol

DEPTH = 64


def _allowed(case):
    if re.fullmatch(r"synthetic-[a-z0-9-]{1,48}", case):
        return
    name = "development.case-ids.json"
    pin = verify_protocol(PROTOCOL_DIR)["artifacts"][name]
    if case not in _pinned_json(PROTOCOL_DIR / name, pin):
        raise ValueError("only pinned development or synthetic cases")


def _visible(query, record):
    if (set(query) != {"case_id", "question", "question_date"}
            or record.get("case_id") != query["case_id"]):
        raise ValueError("unexpected query or case mismatch")
    _allowed(query["case_id"])
    blind_sessions(record)
    cutoff = datetime.fromisoformat(query["question_date"])
    if cutoff.utcoffset() is None:
        raise ValueError("missing question timezone")
    rows = {}
    for session in record["sessions"]:
        source, when = session["source_id"], session["occurred_at"]
        if (not re.fullmatch(r"session-[0-9]{4}", source)
                or datetime.fromisoformat(when).utcoffset() is None):
            raise ValueError("noncanonical source")
        if datetime.fromisoformat(when) > cutoff:
            continue
        for i, turn in enumerate(session["turns"]):
            key = f"{source}.t{i:04d}"
            if key in rows or turn["role"] not in ("user", "assistant"):
                raise ValueError("duplicate turn or bad role")
            text = turn["role"] + ": " + turn["content"]
            if turn["content"].strip() and not re.search(r"<\|[^<>]+\|>|</?think>", text, re.I):
                rows[key] = BlindSession(key, when, text)
    return cutoff, rows


def _rank(keys, allowed, *, exact=False):
    keys = tuple(keys)
    if (len(keys) > DEPTH or len(set(keys)) != len(keys) or not set(keys) <= set(allowed)
            or (exact and set(keys) != set(allowed))):
        raise ValueError("invalid ranking or different candidate pool")
    return keys


def _item(turn):
    source = turn.source_id
    revision = sha256((turn.occurred_at + "\n" + turn.text).encode()).hexdigest()
    return MemoryItem(source, MemoryKind.EVENT, turn.text, 1., datetime.fromisoformat(turn.occurred_at),
                      {"source_event_ids": (source,), "source_revision": revision})


def _bundle(turns):
    values = tuple(map(_item, turns))
    return MemoryBundle((), values, (), (), tuple(Citation(v.id, (v.id,)) for v in values),
                        sum(token_estimate(v.text) for v in values), {}, MemoryCapabilities())


def reader_prompt(contract, turns, *, compact_references=False):
    """Render the same reference view as the native Reader transport."""
    wire, _ = _reference_view(evidence_records((_bundle(turns),)), compact_references)
    return PROMPT + canonical_json({"contract": contract.reader_view(), "evidence": wire})


def _pack(contract, order, count, cap, prefix=(), *, compact_references=False):
    chosen = list(prefix)
    for row in order:
        if len(chosen) >= min(contract.limits.max_evidence_items, contract.query.limit):
            break
        batch = _bundle([*chosen, row])
        if batch.token_estimate > contract.query.token_budget:
            continue
        prompt = reader_prompt(contract, [*chosen, row], compact_references=compact_references)
        n = count(prompt)
        if type(n) is not int or n <= 0:
            raise ValueError("invalid full template counter")
        if n <= cap:
            chosen.append(row)
    return tuple(chosen)


@dataclass(frozen=True)
class FrozenPool:
    contract: QueryContract
    order: tuple[BlindSession, ...]
    initial: tuple[BlindSession, ...]
    ranking_ms: float
    compact_references: bool = False
    # Separate policy pin; the historical packet fingerprint remains stable.
    first_cap: int | None = None

    def __post_init__(self):
        if self.first_cap is not None and (type(self.first_cap) is not int
                or not 0 < self.first_cap <= self.contract.query.token_budget):
            raise ValueError("invalid frozen first-cap")
        if (type(self.compact_references) is not bool or type(self.order) is not tuple or not self.order or len(self.order) > DEPTH
                or any(type(t) is not BlindSession for t in self.order)
                or len({t.source_id for t in self.order}) != len(self.order)
                or type(self.initial) is not tuple
                or tuple(t for t in self.order if t in self.initial) != self.initial):
            raise ValueError("invalid ordered snapshot")

    @property
    def fingerprint(self):
        return digest((self.contract.fingerprint, tuple(map(asdict, self.order)),
                       tuple(t.source_id for t in self.initial), self.compact_references))


def freeze(query, record, *, dense, rerank, count, limits, budget, first_cap,
           compact_references=False):
    """Reuse #82's ranker signatures, exact RRF convention and Top-64 permutation."""
    if type(first_cap) is not int or type(budget) is not int or not 0 < first_cap <= budget:
        raise ValueError("invalid first packet budget")
    started = perf_counter()
    cutoff, pool = _visible(query, record)
    question = query["question"]
    visible = tuple(pool[k] for k in sorted(pool))
    if not visible:
        raise ValueError("no eligible turns")
    lexical = bm25(question, visible, DEPTH)
    semantic = _rank(dense(question, visible, DEPTH), pool)
    if not semantic:
        raise ValueError("missing dense baseline")
    scores = {}
    for ranking in (lexical, semantic):
        for i, k in enumerate(ranking, 1):
            scores[k] = scores.get(k, 0) + Fraction(1, 60 + i)
    hybrid = sorted(scores, key=lambda k: (-scores[k], k))[:DEPTH]
    permutation = _rank(rerank(question, tuple(pool[k] for k in hybrid)), hybrid, exact=True)
    order = tuple(pool[k] for k in permutation)
    ranking_ms = 1000 * (perf_counter() - started)
    memory_query = MemoryQuery(MemoryScope("public-development"), question, limit=DEPTH,
                               token_budget=budget, request_id=query["case_id"],
                               known_at=cutoff, include_current_state=False)
    contract = replace(QueryContract.for_question(memory_query), limits=limits)
    initial = _pack(contract, order, count, first_cap, compact_references=compact_references)
    return FrozenPool(contract, order, initial, ranking_ms, compact_references, first_cap)


def repack(frozen, *, count, budget, first_cap, compact_references):
    """Reuse a single ranked pool for separate full-template budget arms."""
    if (type(frozen) is not FrozenPool or type(compact_references) is not bool
            or type(budget) is not int or type(first_cap) is not int
            or not 0 < first_cap <= budget):
        raise ValueError("invalid repack configuration")
    contract = replace(frozen.contract, query=replace(frozen.contract.query, token_budget=budget))
    initial = _pack(contract, frozen.order, count, first_cap,
                    compact_references=compact_references)
    return FrozenPool(contract, frozen.order, initial, frozen.ranking_ms, compact_references, first_cap)


@dataclass(frozen=True)
class Arm:
    result: ResearchResult
    # Only the final Reader's actual citations, grouped by obligation.
    citations: tuple
    first_packet_sha256: str


class _RecordedReader(BoundedJsonResearchReader):
    last = None

    async def __call__(self, contract, records, allowance):
        self.last = await super().__call__(contract, records, allowance)
        return self.last

    def finish(self, result, *, reviewed, seal):
        if result.status != "answered":
            return Arm(result, (), seal)
        by_key = {r.key: r.source_id for r in result.evidence}
        confirmed = {}
        for event in result.events:
            if event.stage == "reader" and event.outcome == "completed":
                confirmed.clear()
            if event.stage == "premise_review_state" and event.outcome.endswith(":supported"):
                confirmed[event.outcome.rsplit(":", 1)[0]] = set(event.evidence_keys)
        cited = []
        for use in self.last.supports:
            if reviewed and confirmed.get(use.requirement_id) != set(use.evidence_keys):
                raise ValueError("unconfirmed final citation")
            cited.append((use.requirement_id, tuple((by_key[k], k) for k in use.evidence_keys)))
        if not cited:
            raise ValueError("answered without citations")
        return Arm(result, tuple(cited), seal)


class _Snapshot:
    guard_reader_input = True
    supports_history = True  # Only this frozen, cutoff-filtered public projection.

    def __init__(self, frozen, count, active):
        self.frozen, self.count, self.active = frozen, count, active
        self.bound_scope = frozen.contract.query.scope
        self.selected = ()
        self.seal = frozen.fingerprint

    def _check(self, contract):
        if (self.frozen.fingerprint != self.seal or contract.query != self.frozen.contract.query
                or contract.limits != self.frozen.contract.limits):
            raise ValueError("snapshot drift")

    async def search(self, contract, requirement, route, allowance):
        self._check(contract)
        if route != "native":
            raise ValueError("unknown route")
        if requirement is None:
            fresh = self.frozen.initial
        elif self.active:
            remaining = {t.source_id: t for t in self.frozen.order if t not in self.selected}
            ranked = bm25(requirement.search_text, tuple(remaining.values()), DEPTH)
            expanded = _pack(contract, (remaining[k] for k in ranked), self.count,
                             contract.query.token_budget, self.selected,
                             compact_references=self.frozen.compact_references)
            fresh = expanded[len(self.selected):]
        else:
            fresh = ()
        self.selected += fresh
        return RetrievalBatch(_bundle(fresh))

    async def finalize(self, contract, bundles, receipts, allowance):
        self._check(contract)
        expected = evidence_records((_bundle(self.selected),))
        if receipts or evidence_records(bundles) != expected:
            raise ValueError("mismatched read set")
        return FinalizedEvidence(bundles)


async def run_pair(frozen, *, read, plan, review, count, observe, active=False):
    """Do not drop failures. Return private results for later independent scoring.

    The fixed comparison never adds turns. To evaluate active retrieval, use an
    identical first packet and also run a separately frozen full-budget control.
    """
    if (type(frozen) is not FrozenPool or type(active) is not bool or read is review
            or not all(callable(fn) for fn in (read, review, plan, count, observe))):
        raise ValueError("independent transports and frozen pool required")
    results = {}
    for arm in ("rag", "candidate"):
        def meter(*args, tag=arm):
            observe(tag, *args)

        reader = _RecordedReader(read, count_prompt_tokens=count, strict_receipts=True,
                                 receipt_observer=meter,
                                 compact_references=frozen.compact_references)
        backend = _Snapshot(frozen, count, active and arm == "candidate")
        contract = frozen.contract
        if not frozen.initial:
            results[arm] = Arm(ResearchResult("partial", None, "empty_pinned_packet"), (), backend.seal)
            continue
        planner = verifier = None
        if arm == "candidate":
            try:
                contract = decompose_question(contract.query, limits=contract.limits)
            except ValueError as exc:
                if str(exc) not in ("host_day_join_required", "mixed_day_join_requires_explicit_contract"):
                    raise
                results[arm] = Arm(ResearchResult("partial", None, str(exc)), (), backend.seal)
                continue
            verifier = BoundedJsonPremiseVerifier(review, count_prompt_tokens=count,
                                                  receipt_observer=meter,
                                                  compact_references=frozen.compact_references)
            if len(contract.requirements) == 1 and contract.requirements[0].id == "fact":
                planner = BoundedJsonQuestionPlanner(plan, count_prompt_tokens=count,
                                                     receipt_observer=meter)
        loop = EvidenceResearchLoop(backend, reader, premise_verifier=verifier)
        outcome = await loop.answer(contract, question_planner=planner)
        results[arm] = reader.finish(outcome, reviewed=arm == "candidate", seal=backend.seal)
    return results
