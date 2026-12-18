"""Development-only paired turn delivery through SQLite and the offline Reader.

No answer key or gold session identifiers reach run(). The score command joins
only the frozen 50 case IDs. Output contains coordinates, counts and no prose.
"""
import argparse
import asyncio
from collections import Counter
from datetime import datetime
from dataclasses import replace
import json
from pathlib import Path
import re
import tempfile
from time import perf_counter

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryEvent, MemoryItem, MemoryKind, MemoryQuery
from agent_memory.retrieval.bundle import BundleBudget, pack_memory_bundle
from agent_memory.runtime import MemoryLimits
from agent_memory.retrieval.evidence import MAX_SOURCE_WINDOW_CHARS, SourceEvidence
from agent_memory.retrieval.evidence_research_reader import (
    GENERATION_OUTCOMES, ExtractiveEvidenceReader,
)
from agent_memory.retrieval.fusion import FusedCandidate
from agent_memory.retrieval.minimum_evidence import EvidenceAnswer, minimum_evidence
from agent_memory.retrieval.premise_discovery import focused_premises, ranked_evidence, _context_interval
from agent_memory.retrieval.analyzer import lexical_terms, query_content_anchors
from agent_memory.retrieval.coverage_plan import _term_key
from agent_memory.retrieval.joint_packing import requires_context
from agent_memory.sqlite import SQLiteMemoryRepository
from examples.v8_evidence_answer import REVISION, offline_readers
from examples.v8_span_selector import REVISION as SPANQA_REVISION, offline_span_reader

from . import development_retrieval as dev
from .public_retrieval import BlindSession, DATASET_SHA256, blind_sessions, bm25, sha, stable
from .v8_preflight import PROTOCOL_DIR, verify_protocol

PROTOCOL = "v8-development-turn-reader/15"
PAIR_BUDGET = 256
PAIR_ARMS = ("extractive", "generative", "compact", "span", "spanqa", "native256", "native256_rescue")
FALLBACK = 384
BUDGETS = (128, 256, FALLBACK, 512)
ARMS = ("whole", "discover", "focused")
DEPTH = 8
INPUT = 512
# Independent bounded candidate stage; the Reader still uses its own exact cap.
CANDIDATE_CAP = DEPTH * MAX_SOURCE_WINDOW_CHARS
CANDIDATE_BUDGET = BundleBudget(max_items=DEPTH, max_characters=CANDIDATE_CAP,
                                max_tokens=CANDIDATE_CAP)
CANDIDATE_LIMITS = MemoryLimits(max_recall_items=DEPTH, max_context_tokens=CANDIDATE_CAP)


def turns(record):
    blind_sessions(record)  # Reject labels even when they are nested inside turns.
    result = {}
    for session in record["sessions"]:
        for i, turn in enumerate(session["turns"]):
            key = f"{session['source_id']}.t{i:04d}"
            if key in result:
                raise ValueError("duplicate turn occurrence")
            result[key] = BlindSession(key, session["occurred_at"], turn["role"] + ": " + turn["content"])
    return result


def speaker_order(question, candidates):
    """Promote at most six in-role hits, preserving room for other speakers."""
    if re.search(r"\b(?:your|assistant|you\s+(?:tell|told|suggest\w*|recommend\w*|say|said|give|gave|mention\w*|advise\w*|provide\w*))\b", question, re.I):
        role = "assistant: "
    elif re.search(r"\b(?:i|my|mine|me|we|our)\b", question, re.I):
        role = "user: "
    else:
        return candidates[:DEPTH]
    preferred = [r for r in candidates if r.text.startswith(role)][:DEPTH - 2]
    chosen = {r.source_id for r in preferred}
    return (preferred + [r for r in candidates if r.source_id not in chosen])[:DEPTH]


def ranked(question, record, *, baseline=None, role_aware=True):
    rows = turns(record)
    order = bm25(question, list(rows.values()), 2 * DEPTH)
    if baseline is not None:
        baseline.extend(order[:DEPTH])
    candidates = [rows[k] for k in order]
    return speaker_order(question, candidates) if role_aware else candidates[:DEPTH]


class FrozenPool:
    """Rank once. The real provider still validates all occurrences before dispatch."""
    requires_delivery_guard = True

    def __init__(self, scope, question, candidates):
        self.scope, self.question, self.candidates = scope, question, candidates

    async def retrieve(self, query, current_state):
        if query.scope != self.scope or query.text != self.question or current_state:
            raise ValueError("unexpected fixture query")
        return pack_memory_bundle(self.scope, self.candidates, budget=CANDIDATE_BUDGET,
                                  request_id=query.request_id).bundle


async def seed(db, scope, question, rows):
    repo = SQLiteMemoryRepository(db)
    await repo.initialize()
    candidates = []
    async with repo.unit_of_work() as uow:
        for rank, row in enumerate(rows, 1):
            if len(row.text) > MAX_SOURCE_WINDOW_CHARS:
                continue  # No silent truncation or replacement beyond the frozen top eight.
            key, time = row.source_id, datetime.fromisoformat(row.occurred_at)
            await uow.append_event(MemoryEvent(scope, "agent.memory", row.text, id=key,
                                               occurred_at=time, ingested_at=time))
            item = MemoryItem(key, MemoryKind.EVENT, row.text, 1 / rank, time,
                              {"source_event_ids": (key,)})
            candidates.append(FusedCandidate(item, item.score, (key,), (("lexical", rank),), ("bm25",)))
    return FrozenPool(scope, question, candidates)


def literal_digest(value):
    """A strict text diagnostic. Do not disclose predictions in the public trace."""
    if not isinstance(value, str) or not value.strip():
        return None
    return stable("literal/" + " ".join(value.casefold().split()))


def whole_prefix(bundle, question, count):
    """Try whole messages in rank order, skipping a message if the prompt would overflow."""
    refs = ()
    for m in bundle.relevant_memories:
        trial = refs + (SourceEvidence.from_quote(m.id, m.text),)
        packet = minimum_evidence(bundle, question, ((trial,),), count_input=count,
                                  input_budget=INPUT, item_limit=DEPTH)
        if packet.status == "covered":
            refs = trial
    return ((refs,),) if refs else None


def coordinates(refs):
    return [[r.source_id, r.span.start, r.span.end] for r in refs]


def validate_generation_audit(audit, calls, output, delivered):
    if not calls:
        if audit is not None:
            raise ValueError("generation audit without dispatch")
        return
    if (type(audit) is not dict
            or set(audit) != {"reason", "rendered_tokens", "output_cap_reached"}
            or audit["reason"] not in GENERATION_OUTCOMES
            or type(audit["output_cap_reached"]) is not bool
            or audit["output_cap_reached"] != (output == 48)
            or (audit["reason"] == "empty_decoded") != (audit["rendered_tokens"] is None)
            or (audit["rendered_tokens"] is not None
                and (type(audit["rendered_tokens"]) is not int or audit["rendered_tokens"] < 0))
            or (delivered and audit["reason"] != "accepted")):
        raise ValueError("invalid generation audit")


def span_supported(question, answer, source):
    """Conservative English development filter. Lexical overlap is not entailment."""
    if ExtractiveEvidenceReader._in_source(answer, [{"text": question}]):
        return False
    stop = set("what which where when why how who whom whose was were have had has did does "
               "the and for from this that with about into during after before there they "
               "their you your mine our would could should tell remember please".split())

    def terms(text):
        return {word for word in re.findall(r"\w+", text.casefold())
                if (len(word) >= 3 or word.isnumeric()) and word not in stop}

    anchors = terms(question)
    return bool(anchors) and len(anchors & terms(source)) * 3 >= 2 * len(anchors)


def rescue_ordinary(question, bundle, baseline, count):
    """Research-only prefix alternatives; never drop an existing source ID.

    Keep all qualified turns intact. A compact prefix retains role and every
    detected anchor, date, number and contextual sentence. Neither lexical
    coverage nor additional source IDs establishes semantic sufficiency.
    """
    diagnostics = {}
    native = ranked_evidence(question, bundle, count_input=count,
                             input_budget=PAIR_BUDGET, item_limit=DEPTH,
                             diagnostics=diagnostics)
    if native != baseline:
        raise ValueError("native plan differs from local replay")
    if diagnostics["branch"] != "ordinary_fill" or not baseline.citations:
        return baseline
    terms = {_term_key(t) for t in query_content_anchors(question)}
    if not terms:
        return baseline
    initial = {ref.source_id: ref for ref in baseline.citations}
    rows = bundle.relevant_memories

    def short(m):
        whole = SourceEvidence.from_quote(m.id, m.text)
        if requires_context(m.text):
            return whole
        ref = _context_interval(m, terms)
        # Preserve the original leading speaker and possible antecedents.
        return replace(ref, span=replace(ref.span, start=0))

    def pack(refs):
        return minimum_evidence(bundle, question, ((tuple(refs.values()),),),
                                count_input=count, input_budget=PAIR_BUDGET,
                                item_limit=DEPTH)

    best = baseline
    for shrink in (False, True):
        refs = dict(initial)
        if shrink:
            refs = {m.id: short(m) for m in rows if m.id in initial}
        candidate = pack(refs)
        if candidate.status != "covered":
            continue
        for m in rows:
            if m.id in refs or not terms.intersection(map(_term_key, lexical_terms(m.text))):
                continue
            for ref in (SourceEvidence.from_quote(m.id, m.text), short(m)):
                trial = {**refs, m.id: ref}
                proposed = pack(trial)
                if proposed.status == "covered":
                    refs, candidate = trial, proposed
                    break
        if (len(refs) > len(initial) and
                (len(candidate.citations), -candidate.input_tokens) >
                (len(best.citations), -best.input_tokens)):
            best = replace(candidate, status="partial")
    return best


async def paired_read(memory, question, packet, pool, reader, generative, compact, span, spanqa, sent, audit, bundle, scope, *, native_only=False):
    """Shared FLAN plan plus native MiniLM 256-token control and rescue.

    Use 384 only if the 256-token plan exceeded budget, before any dispatch.
    All routes retain the 512-token full prompt and 48-token output caps.
    The plan is not a declaration of semantic sufficiency.
    """
    shared = packet
    planned = coordinates(packet.citations) if packet is not None else []
    result = dict(plan_status=packet.status if packet is not None else None, planned=planned, arms={})
    native = None
    arms = (("native256", spanqa),) if native_only else zip(
        PAIR_ARMS, (reader, generative, compact, span, spanqa, spanqa, spanqa), strict=True)
    for name, bound_reader in arms:
        sent.clear()
        audit.clear()
        start = perf_counter()
        packet = shared
        if name == "native256":
            packet = await memory.prepare_evidence(question, reader=bound_reader, input_budget=PAIR_BUDGET)
            planned = coordinates(packet.citations)
            native = packet
            result["native_plan"] = dict(spans=planned, tokens=packet.input_tokens or 0,
                                         status=packet.status)
        elif name == "native256_rescue":
            counter = bound_reader.evidence_counter(MemoryQuery(scope, question), PAIR_BUDGET)
            packet = rescue_ordinary(question, bundle, native, counter)
            planned = coordinates(packet.citations)
            result["rescue_plan"] = dict(spans=planned, tokens=packet.input_tokens or 0,
                                         status=packet.status)
        if name in ("native256", "native256_rescue"):
            if sent or audit or (planned and not 0 < packet.input_tokens <= PAIR_BUDGET):
                raise ValueError("invalid native plan")
        answer = (await memory.answer_from_evidence(
            question, ((packet.citations,),), reader=bound_reader
        ) if planned else EvidenceAnswer(packet.status))
        evidence = [e for request in sent for e in request["evidence"]]
        actual = [[e["id"], e["start"], e["end"]] for e in evidence]
        delivered = coordinates(answer.citations)
        declared = coordinates(answer.reader_citations)
        if (len(sent) != answer.total_model_calls or len(sent) > 1
                or (name in ("native256", "native256_rescue") and sent and answer.input_tokens != packet.input_tokens)
                or (sent and actual != planned)
                or any(pool[e["id"]][e["start"]:e["end"]] != e["text"] for e in evidence)
                or (delivered and delivered != actual)
                or bool(delivered) != bool(answer.answer)
                or any(ref not in delivered for ref in declared)
                or (name != "extractive" and (bool(declared) != bool(delivered)
                                               or (delivered and answer.status != "proposed")))
                or (name == "extractive" and declared)
                or (sent and not (0 < answer.input_tokens == answer.counted_input <= INPUT
                                  and 0 <= answer.output_tokens <= 48))):
            raise ValueError("paired Reader trace mismatch")
        if len(audit) != (len(sent) if name != "extractive" else 0):
            raise ValueError("generation audit count mismatch")
        observation = audit[0] if audit else None
        if name != "extractive":
            validate_generation_audit(observation, len(sent), answer.output_tokens or 0, delivered)
        if name == "span":
            result["span_supported"] = bool(len(declared) == 1 and span_supported(
                question, answer.answer, pool[declared[0][0]][declared[0][1]:declared[0][2]]))
        result["arms"][name] = dict(
            status=answer.status, sent=actual, delivered=delivered, declared=declared,
            generation_audit=observation,
            literal=literal_digest(answer.answer), reader_literal=literal_digest(answer.reader_answer),
            calls=len(sent), input=answer.input_tokens or 0, output=answer.output_tokens or 0,
            ms=round(1000 * (perf_counter() - start), 2),
        )
    return result


async def replay(db, query, record, reader, sent, count, generative=None, generative_audit=None, compact=None, span=None, spanqa=None):
    if len({x is None for x in (generative, compact, span, spanqa)}) != 1 or (generative is not None and generative_audit is None):
        raise ValueError("paired generation requires both adapters and a host audit")
    if set(query) != {"case_id", "question", "question_date"} or query["case_id"] != record["case_id"]:
        raise ValueError("invalid blind query")
    question = query["question"]
    rows = ranked(question, record)
    scope = MemoryScope("development", session_id=query["case_id"])
    pipeline = await seed(db, scope, question, rows)
    async with AgentMemory.local(db, scope=scope, recall_pipeline=pipeline,
                                 limits=CANDIDATE_LIMITS) as memory:
        bundle = await memory.recall(question)
        pool = {m.id: m.text for m in bundle.relevant_memories}
        expected = {r.source_id: r.text for r in rows if len(r.text) <= MAX_SOURCE_WINDOW_CHARS}
        if pool != expected:
            raise ValueError("frozen eligible candidates changed before Reader selection")
        result = dict(case_id=query["case_id"], ranking=[r.source_id for r in rows], pool=list(pool),
                      oversized=sum(len(r.text) > MAX_SOURCE_WINDOW_CHARS for r in rows), arms={})
        for arm in ARMS:
            start = perf_counter()
            sent.clear()
            options = whole_prefix(bundle, question, count) if arm == "whole" else None
            if arm == "focused":
                # Declare one whole-or-compact primary group and its updates.
                # This is an offline proposal, never a trusted production answer.
                selection = focused_premises(question, bundle)
                answer = (await memory.answer_from_evidence(question, selection.premises, reader=reader)
                          if selection.premises else EvidenceAnswer(selection.status))
            elif arm == "whole" and not options:
                answer = EvidenceAnswer("over_budget" if pool else "empty_pool")
            else:
                answer = await memory.answer_from_evidence(question, options, reader=reader,
                                                           discover=arm == "discover")
            planned = ([[r.source_id, r.span.start, r.span.end] for r in options[0][0]]
                       if options is not None else None)
            evidence = [e for packet in sent for e in packet["evidence"]]
            spans = [[e["id"], e["start"], e["end"]] for e in evidence]
            delivered = [[r.source_id, r.span.start, r.span.end] for r in answer.citations]
            if (len(sent) != answer.total_model_calls or len(sent) > 1
                    or any(pool[e["id"]][e["start"]:e["end"]] != e["text"] for e in evidence)
                    or (delivered and delivered != spans) or bool(delivered) != bool(answer.answer)
                    or (sent and not (0 < answer.input_tokens == answer.counted_input <= INPUT
                                      and 0 <= answer.output_tokens <= 48))):
                raise ValueError("Reader and citation trace mismatch")
            status = "proposed" if arm == "focused" and delivered else answer.status
            result["arms"][arm] = dict(status=status, sent=spans, delivered=delivered,
                                       literal=literal_digest(answer.answer),
                                       reader_literal=literal_digest(answer.reader_answer),
                                       planned=sorted(planned) if planned else None,
                                       calls=len(sent), input=answer.input_tokens or 0,
                                       output=answer.output_tokens or 0,
                                       ms=round(1000 * (perf_counter() - start), 2))
        sent.clear()
        result["handoff"] = {}
        pair_packet = None
        for limit in BUDGETS:
            packet = await memory.prepare_evidence(question, reader=reader, input_budget=limit)
            if limit == PAIR_BUDGET or (limit == FALLBACK and pair_packet.status == "over_budget"):
                pair_packet = packet
            diagnostics = {}
            traced = ranked_evidence(question, bundle, count_input=count,
                                     input_budget=limit, item_limit=DEPTH, diagnostics=diagnostics)
            if traced != packet:
                raise ValueError("diagnostic replay differs from native handoff")
            spans = [[r.source_id, r.span.start, r.span.end] for r in packet.citations]
            if sent or bool(spans) != (packet.status == "partial"):
                raise ValueError("unexpected handoff or Reader dispatch")
            if spans:
                evidence = json.loads(packet.prompt)["evidence"]
                if (count(packet.prompt) != packet.input_tokens or not 0 < packet.input_tokens <= limit
                        or spans != [[e["id"], e["start"], e["end"]] for e in evidence]
                        or any(pool[e["id"]][e["start"]:e["end"]] != e["text"] for e in evidence)):
                    raise ValueError("unbound handoff evidence")
            result["handoff"][str(limit)] = dict(status=packet.status, spans=spans,
                                                 rendered_tokens=packet.input_tokens or 0,
                                                 diagnostics=diagnostics)
        if generative is not None:
            result["paired"] = await paired_read(memory, question, pair_packet, pool,
                                                  reader, generative, compact, span, spanqa, sent, generative_audit, bundle, scope)
        return result


async def bm25_native_control(db, query, record, spanqa, sent, audit):
    """Independent BM25 Top 8, same guarded path, exact tokenizer and cap."""
    if set(query) != {"case_id", "question", "question_date"} or query["case_id"] != record["case_id"]:
        raise ValueError("invalid blind control query")
    question = query["question"]
    rows = ranked(question, record, role_aware=False)
    scope = MemoryScope("development", session_id=query["case_id"])
    pipeline = await seed(db, scope, question, rows)
    async with AgentMemory.local(db, scope=scope, recall_pipeline=pipeline,
                                 limits=CANDIDATE_LIMITS) as memory:
        bundle = await memory.recall(question)
        pool = {m.id: m.text for m in bundle.relevant_memories}
        expected = {r.source_id: r.text for r in rows if len(r.text) <= MAX_SOURCE_WINDOW_CHARS}
        if pool != expected:
            raise ValueError("frozen BM25 eligible candidates changed")
        result = await paired_read(memory, question, None, pool, None, None, None, None,
                                   spanqa, sent, audit, bundle, scope, native_only=True)
        return dict(ranking=[r.source_id for r in rows], pool=list(pool),
                    plan=result["native_plan"], reader=result["arms"]["native256"])


async def run(prepared, model_dir, output, selector_dir):
    from transformers import AutoTokenizer

    verify_protocol(PROTOCOL_DIR)
    selected, _ = dev.pinned_inputs(prepared)
    queries = dev.read_selected(prepared / "queries.jsonl", selected)
    records = dev.read_selected(prepared / "corpus.jsonl", selected)
    tokenizer = AutoTokenizer.from_pretrained(model_dir, local_files_only=True)
    sent = []
    audit = []
    readers = offline_readers(model_dir, sent, include_generative=True,
                              generative_audit=audit.append)
    reader = readers["text"]
    spanqa = offline_span_reader(selector_dir, sent, audit.append)

    def count(prompt):
        return len(tokenizer(ExtractiveEvidenceReader.render(prompt), truncation=False).input_ids)

    with tempfile.TemporaryDirectory() as root:
        rows = []
        for cid in sorted(selected):
            row = await replay(Path(root) / f"{cid}.db", queries[cid], records[cid], reader, sent, count,
                               generative=readers["generative"], generative_audit=audit,
                               compact=readers["compact"], span=readers["span"], spanqa=spanqa)
            row["bm25_native256"] = await bm25_native_control(
                Path(root) / f"{cid}.bm25.db", queries[cid], records[cid], spanqa, sent, audit)
            rows.append(row)
    dev.write_new(output, dict(protocol=PROTOCOL, dataset=DATASET_SHA256, reader=REVISION, spanqa=SPANQA_REVISION, rows=rows))


def labels(raw):
    """Neutral occurrence IDs. A repeated string in a different turn earns no credit."""
    result = {}
    for s, session in enumerate(raw["haystack_sessions"]):
        kept = (t for t in session if t["role"] in ("user", "assistant"))
        for i, turn in enumerate(kept):
            if turn.get("has_answer") is True and turn["content"].strip():
                start = len(turn["role"]) + 2
                result[f"session-{s:04d}.t{i:04d}"] = (start, start + len(turn["content"]))
    return result


def coverage(spans, gold):
    hit = full = 0
    for key, (a, b) in gold.items():
        pieces = [(max(i, a) - a, min(j, b) - a) for k, i, j in spans if k == key and i < b and j > a]
        length = dev.merged_length(pieces, b - a)
        hit += int(length > 0)
        full += int(length == b - a)
    return dict(any_turns=hit, full_turns=full, all_full=int(bool(gold) and full == len(gold)))


def score_bm25_native(control, order, gold, reference, abstain):
    """Check independent ranking, source coordinates and actual input before scoring."""
    sizes = {r.source_id: len(r.text) for r in order}
    eligible = {k for k, n in sizes.items() if n <= MAX_SOURCE_WINDOW_CHARS}
    pool = control["pool"]
    if control["ranking"] != list(sizes) or len(pool) != len(eligible) or set(pool) != eligible:
        raise ValueError("invalid frozen BM25 ranking")
    plan, rec = control["plan"], control["reader"]
    spans, tokens = plan["spans"], plan["tokens"]
    if (type(tokens) is not int or not 0 <= tokens <= PAIR_BUDGET
            or bool(spans) != (plan["status"] == "partial") or bool(spans) != bool(tokens)
            or len({k for k, _, _ in spans}) != len(spans)
            or any(k not in eligible or not 0 <= i < j <= sizes[k] for k, i, j in spans)):
        raise ValueError("invalid frozen BM25 plan")
    if (type(rec["calls"]) is not int or rec["calls"] not in (0, 1)
            or bool(rec["sent"]) != bool(rec["calls"])
            or (rec["calls"] and (rec["input"] != tokens or rec["sent"] != spans))
            or (not rec["calls"] and rec["input"] != 0) or rec["output"] != 0
            or (rec["delivered"] and rec["delivered"] != rec["sent"])
            or any(ref not in rec["delivered"] for ref in rec["declared"])
            or len(rec["declared"]) != int(bool(rec["delivered"]))
            or (rec["delivered"] and rec["status"] != "proposed")
            or bool(rec["literal"]) != bool(rec["delivered"])
            or rec["literal"] != rec["reader_literal"]):
        raise ValueError("invalid frozen BM25 Reader receipt")
    validate_generation_audit(rec["generation_audit"], rec["calls"], rec["output"], rec["delivered"])
    cov = {stage: coverage(rec[stage], gold) for stage in ("sent", "delivered", "declared")}
    exact = int(bool(reference) and rec["literal"] == reference)
    return dict(pool_turns=len(gold.keys() & eligible), pool_all=int(bool(gold) and gold.keys() <= eligible),
                **cov, comparable=int(bool(reference)), exact=exact,
                exact_all_sources=int(exact and cov["declared"]["all_full"]),
                calls=rec["calls"], input=rec["input"], output=rec["output"],
                proposal=int(bool(rec["delivered"])), returns_on_abstention=int(abstain and bool(rec["delivered"])),
                status=rec["status"], ms=rec["ms"])


def score(prepared, frozen, data, output, expected_sha):
    if sha(frozen) != expected_sha:
        raise ValueError("frozen Reader trace digest mismatch")
    verify_protocol(PROTOCOL_DIR)
    selected, _ = dev.pinned_inputs(prepared)
    trace = json.loads(frozen.read_text(encoding="utf-8"))
    if (trace["protocol"] != PROTOCOL or trace["dataset"] != DATASET_SHA256 or sha(data) != DATASET_SHA256
            or trace["reader"] != REVISION or trace["spanqa"] != SPANQA_REVISION or [r["case_id"] for r in trace["rows"]] != sorted(selected)):
        raise ValueError("unexpected evidence run identity or cohort")
    raw = {key: row for row in json.loads(data.read_text(encoding="utf-8"))
           if (key := "case-" + stable(row["question_id"])[:24]) in selected}
    records = dev.read_selected(prepared / "corpus.jsonl", selected)
    queries = dev.read_selected(prepared / "queries.jsonl", selected)
    totals, per_case = Counter(), []
    arms = {a: {k: Counter() for k in ("sent", "delivered", "status", "usage", "literal")} for a in ARMS}
    handoff = {str(b): Counter() for b in BUDGETS}
    branches = {str(b): Counter() for b in BUDGETS}
    budget_failures = []
    paired = {a: {k: Counter() for k in ("sent", "delivered", "declared", "status", "usage", "literal")}
              for a in PAIR_ARMS}
    pair_counts = Counter()
    bm25_totals, bm25_comparison = Counter(), Counter()
    guarded = Counter()
    generation_reasons = {a: Counter() for a in PAIR_ARMS if a != "extractive"}
    generation_caps = {a: Counter() for a in generation_reasons}
    for row in trace["rows"]:
        key = row["case_id"]
        truth = raw[key]
        abstain = "_abs" in truth["question_id"]
        gold = {} if abstain else labels(truth)
        baseline = []
        order = ranked(queries[key]["question"], records[key], baseline=baseline)
        old_hits = gold.keys() & set(baseline)
        sizes = {r.source_id: len(r.text) for r in order}
        pool = set(row["pool"])
        eligible = {key for key, size in sizes.items() if size <= MAX_SOURCE_WINDOW_CHARS}
        if (row["ranking"] != list(sizes) or pool != eligible or len(row["pool"]) != len(pool)
                or set(row["arms"]) != set(ARMS)):
            raise ValueError("unexpected candidate identity")
        new_hits = gold.keys() & pool
        totals.update(bm25_hits=len(old_hits), bm25_complete=int(bool(gold) and len(old_hits) == len(gold)),
                      gained=len(new_hits - old_hits), lost=len(old_hits - new_hits), cases=1, scored_cases=int(bool(gold)), labelled_turns=len(gold),
                      abstention_cases=int(abstain), oversized=row["oversized"],
                      top8_turns=len(gold.keys() & sizes.keys()), pool_turns=len(gold.keys() & pool),
                      pool_all=int(bool(gold) and gold.keys() <= pool))
        detail = dict(case_id=key, gained=len(new_hits - old_hits), lost=len(old_hits - new_hits), labelled_turns=len(gold), category=truth["question_type"],
                      pool_turns=len(gold.keys() & pool))
        if set(row["handoff"]) != set(handoff):
            raise ValueError("unexpected evidence budget")
        for limit, packet in row["handoff"].items():
            spans = packet["spans"]
            if (any(k not in pool or not 0 <= i < j <= sizes[k] for k, i, j in spans)
                    or bool(spans) != (packet["status"] == "partial")
                    or bool(spans) != bool(packet["rendered_tokens"])
                    or not 0 <= packet["rendered_tokens"] <= int(limit)
                    or len({s[0] for s in spans}) != len(spans)):
                raise ValueError("invalid handoff")
            diagnostic = packet["diagnostics"]
            id_fields = ("dependent_ids", "initial_ids", "update_ids", "mandatory_ids")
            if (set(diagnostic) != {"branch", "mandatory_status", "mandatory_tokens", *id_fields}
                    or diagnostic["branch"] not in {"ordinary_fill", "dependent_all", "mandatory_update",
                                                   "empty_pool", "incomplete_source"}
                    or any(not isinstance(diagnostic[field], list)
                           or not set(diagnostic[field]) <= pool
                           or len(set(diagnostic[field])) != len(diagnostic[field]) for field in id_fields)
                    or diagnostic["mandatory_status"] not in {None, "covered", "over_budget",
                                                             "item_limit", "missing_premise", "search_limit"}
                    or (diagnostic["mandatory_tokens"] is not None
                        and (type(diagnostic["mandatory_tokens"]) is not int or diagnostic["mandatory_tokens"] <= 0))):
                raise ValueError("invalid diagnostic coordinates or budget")
            branches[limit][diagnostic["branch"] + ":" + packet["status"]] += 1
            if packet["status"] == "over_budget" and gold:
                budget_failures.append(dict(case_id=key, budget=int(limit),
                                            **diagnostic))
            detail["diagnostics_" + limit] = diagnostic
            values = coverage(spans, gold)
            handoff[limit].update(values)
            handoff[limit].update(packets=int(bool(spans)), rendered_tokens=packet["rendered_tokens"])
            detail["handoff_" + limit] = values
        for arm, rec in row["arms"].items():
            if (rec["delivered"] and rec["delivered"] != rec["sent"]
                    or (arm == "whole" and rec["calls"] and sorted(rec["sent"]) != rec["planned"])
                    or any(k not in pool or not 0 <= i < j <= sizes[k]
                           for k, i, j in rec["sent"] + (rec["planned"] or []))):
                raise ValueError("inconsistent evidence coordinates")
            for stage in ("sent", "delivered"):
                values = coverage(rec[stage], gold)
                arms[arm][stage].update(values)
                detail[f"{arm}_{stage}"] = values
            if bool(rec["literal"]) != bool(rec["delivered"]) or bool(rec["reader_literal"]) != bool(rec["literal"]):
                raise ValueError("unbound Reader proposal")
            reference = literal_digest(truth["answer"]) if gold else None
            arms[arm]["literal"].update(
                comparable=int(bool(reference)),
                reader_exact=int(bool(reference) and rec["reader_literal"] == reference),
                delivered_exact=int(bool(reference) and rec["literal"] == reference),
                exact_with_all_sources=int(bool(reference) and rec["literal"] == reference and detail[arm + "_delivered"]["all_full"]),
            )
            arms[arm]["status"][rec["status"]] += 1
            arms[arm]["usage"].update(calls=rec["calls"], input=rec["input"], output=rec["output"],
                                      returns_on_abstention=int(abstain and bool(rec["delivered"])))
        pair = row["paired"]
        frozen_plan = row["handoff"][str(PAIR_BUDGET)]
        if frozen_plan["status"] == "over_budget":
            frozen_plan = row["handoff"][str(FALLBACK)]
            pair_counts["fallback_plans"] += int(bool(frozen_plan["spans"]))
        planned = pair["planned"]
        if (planned != frozen_plan["spans"] or pair["plan_status"] != frozen_plan["status"]
                or set(pair["arms"]) != set(PAIR_ARMS)):
            raise ValueError("paired plan differs from frozen handoff")
        pair_counts.update(cases=1, planned=int(bool(planned)),
                           both_dispatched=int(all(pair["arms"][a]["calls"] == 1 for a in ("extractive", "generative"))),
                           generative_both_dispatched=int(all(pair["arms"][a]["calls"] == 1 for a in ("generative", "compact"))))
        native = pair["native_plan"]
        spans = native["spans"]
        if (bool(spans) != (native["status"] == "partial")
                or bool(spans) != bool(native["tokens"]) or not 0 <= native["tokens"] <= PAIR_BUDGET
                or len({k for k, _, _ in spans}) != len(spans)
                or any(k not in pool or not 0 <= i < j <= sizes[k] for k, i, j in spans)):
            raise ValueError("invalid frozen native plan")
        rescue = pair["rescue_plan"]
        if (bool(rescue["spans"]) != (rescue["status"] == "partial")
                or bool(rescue["spans"]) != bool(rescue["tokens"])
                or not 0 <= rescue["tokens"] <= PAIR_BUDGET
                or len({k for k, _, _ in rescue["spans"]}) != len(rescue["spans"])
                or any(k not in pool or not 0 <= i < j <= sizes[k] for k, i, j in rescue["spans"])
                or not {k for k, _, _ in spans} <= {k for k, _, _ in rescue["spans"]}):
            raise ValueError("invalid frozen rescue plan")
        pair_counts["rescue_changed"] += int(rescue != native)
        for arm, rec in pair["arms"].items():
            plan = native if arm == "native256" else rescue if arm == "native256_rescue" else None
            planned = plan["spans"] if plan is not None else pair["planned"]
            if plan is not None and rec["calls"] and rec["input"] != plan["tokens"]:
                raise ValueError("native input differs from plan")
            if (rec["calls"] not in (0, 1) or bool(rec["sent"]) != bool(rec["calls"])
                    or (rec["sent"] and rec["sent"] != planned)
                    or (rec["delivered"] and rec["delivered"] != rec["sent"])
                    or any(ref not in rec["delivered"] for ref in rec["declared"])
                    or (arm == "extractive" and rec["declared"])
                    or (arm != "extractive" and (bool(rec["declared"]) != bool(rec["delivered"])
                                                  or (rec["delivered"] and rec["status"] != "proposed")))
                    or bool(rec["literal"]) != bool(rec["delivered"])
                    or bool(rec["reader_literal"]) != bool(rec["literal"])
                    or (rec["calls"] and not (0 < rec["input"] <= INPUT and 0 <= rec["output"] <= 48))
                    or (not rec["calls"] and (rec["input"] or rec["output"]))):
                raise ValueError("invalid paired Reader trace")
            if arm in ("spanqa", "native256", "native256_rescue") and rec["output"] != 0:
                raise ValueError("discriminative Reader generated tokens")
            observation = rec["generation_audit"]
            if arm != "extractive":
                validate_generation_audit(observation, rec["calls"], rec["output"], rec["delivered"])
                if observation is not None:
                    generation_reasons[arm][observation["reason"]] += 1
                    generation_caps[arm][observation["reason"]] += int(observation["output_cap_reached"])
            elif observation is not None:
                raise ValueError("unexpected extractive generation audit")
            for stage in ("sent", "delivered", "declared"):
                values = coverage(rec[stage], gold)
                paired[arm][stage].update(values)
                detail[f"paired_{arm}_{stage}"] = values
            reference = literal_digest(truth["answer"]) if gold else None
            paired[arm]["literal"].update(
                comparable=int(bool(reference)),
                reader_exact=int(bool(reference) and rec["reader_literal"] == reference),
                delivered_exact=int(bool(reference) and rec["literal"] == reference),
            )
            paired[arm]["literal"]["exact_with_all_declared_sources"] += int(
                bool(reference) and rec["literal"] == reference
                and detail[f"paired_{arm}_declared"]["all_full"])
            if arm == "native256":
                base = pair["arms"]["spanqa"]
                hit = bool(reference) and rec["literal"] == reference
                old = bool(reference) and base["literal"] == reference
                pair_counts.update(native_gained_exact=int(hit and not old),
                                   native_lost_exact=int(old and not hit))
            if arm == "native256_rescue":
                base = pair["arms"]["native256"]
                hit = bool(reference) and rec["literal"] == reference
                old = bool(reference) and base["literal"] == reference
                pair_counts.update(rescue_gained_exact=int(hit and not old),
                                   rescue_lost_exact=int(old and not hit),
                                   rescue_gained_sources=int(detail["paired_native256_rescue_sent"]["all_full"] and
                                                             not detail["paired_native256_sent"]["all_full"]),
                                   rescue_lost_sources=int(detail["paired_native256_sent"]["all_full"] and
                                                           not detail["paired_native256_rescue_sent"]["all_full"]))
            if arm == "span":
                keep = pair["span_supported"]
                if type(keep) is not bool or (keep and len(rec["declared"]) != 1):
                    raise ValueError("invalid span gate")
                exact = bool(reference) and rec["literal"] == reference
                guarded.update(proposals=int(keep), returned_on_abstention=int(keep and abstain),
                               literal_exact=int(keep and exact), lost_exact=int(not keep and exact),
                               exact_all_sources=int(keep and exact and detail["paired_span_declared"]["all_full"]))
                detail["span_supported"] = keep
            paired[arm]["status"][rec["status"]] += 1
            paired[arm]["usage"].update(calls=rec["calls"], input=rec["input"], output=rec["output"],
                                       returns_on_abstention=int(abstain and bool(rec["delivered"])))
            detail["paired_" + arm] = {k: rec[k] for k in (
                "status", "calls", "input", "output", "ms", "generation_audit"
            )}
        control = score_bm25_native(row["bm25_native256"],
                                    ranked(queries[key]["question"], records[key], role_aware=False),
                                    gold, reference, abstain)
        bm25_totals.update({k: control[k] for k in (
            "pool_turns", "pool_all", "comparable", "exact", "exact_all_sources",
            "calls", "input", "output", "proposal", "returns_on_abstention")})
        bm25_totals.update({stage + "_" + k: v for stage in ("sent", "delivered", "declared")
                            for k, v in control[stage].items()})
        target = pair["arms"]["native256"]
        hit = int(bool(reference) and target["literal"] == reference)
        complete = detail["paired_native256_sent"]["all_full"]
        old = control["exact"]
        old_complete = control["sent"]["all_full"]
        bm25_comparison.update(gained_exact=int(hit and not old), lost_exact=int(old and not hit),
                               gained_complete=int(complete and not old_complete),
                               lost_complete=int(old_complete and not complete),
                               input_delta=target["input"] - control["input"],
                               calls_delta=target["calls"] - control["calls"],
                               abstention_returns_delta=int(abstain and bool(target["delivered"]))
                               - control["returns_on_abstention"])
        detail["bm25_native256"] = control
        detail["native256_literal_exact"] = hit
        per_case.append(detail)
    report = dict(protocol=PROTOCOL, split="development", trace_sha256=sha(frozen), totals=totals,
                  arms=arms, evidence_only=handoff, selection_branches=branches,
                  budget_failures=budget_failures,
                  bm25_native256=dict(totals=bm25_totals, comparison=bm25_comparison,
                                      reader=SPANQA_REVISION, input_cap=PAIR_BUDGET,
                                      answer_accuracy=None, scope="fixed Top 8 turn replay, not full-store latency"),
                  paired_reader=dict(plan_budget=PAIR_BUDGET, fallback_budget=FALLBACK, span_shadow_gate=guarded, input_cap=INPUT, output_cap=48,
                                     counts=pair_counts, arms=paired, answer_accuracy=None,
                                     generation_outcomes=generation_reasons["generative"],
                                     output_cap_by_outcome=generation_caps["generative"],
                                      compact_generation_outcomes=generation_reasons["compact"],
                                      compact_output_cap_by_outcome=generation_caps["compact"],
                                     span_generation_outcomes=generation_reasons["span"],
                                     span_output_cap_by_outcome=generation_caps["span"],
                                     span_attribution="host_unique_source_match",
                                     spanqa_outcomes=generation_reasons["spanqa"],
                                      native256_outcomes=generation_reasons["native256"],
                                     rescue_outcomes=generation_reasons["native256_rescue"],
                                     spanqa_model=SPANQA_REVISION,
                                     spanqa_attribution="host_context_offset",
                                     spanqa_input_accounting="MiniLM tokenizer, not FLAN tokenizer",
                                     citation_entailment=None),
                  answer_accuracy=None, official_score_equivalent=False)
    print(json.dumps(report, sort_keys=True))
    dev.write_new(output, {**report, "cases": per_case})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["run", "score"])
    for name in ("prepared", "output", "model", "selector", "frozen", "data"):
        parser.add_argument("--" + name, type=Path, required=name in ("prepared", "output"))
    parser.add_argument("--frozen-sha256")
    args = parser.parse_args()
    if args.stage == "run":
        if not args.selector:
            parser.error("run requires the pinned selector model directory")
        asyncio.run(run(args.prepared, args.model, args.output, args.selector))
    else:
        if not args.frozen_sha256:
            parser.error("score requires a digest frozen before label access")
        score(args.prepared, args.frozen, args.data, args.output, args.frozen_sha256)
