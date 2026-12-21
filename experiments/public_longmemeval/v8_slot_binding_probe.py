"""Development-only exact-budget joint lexical witness selection.
Preserve every detected update; compare frozen plans, never infer sufficiency.
Prior explicit-slot and oracle helpers retained for reproducibility.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from itertools import product
import json
import re
from pathlib import Path
import tempfile
from time import perf_counter

from agent_memory import AgentMemory, MemoryScope
from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from agent_memory.retrieval.bundle import BundleBudget, pack_memory_bundle
from agent_memory.retrieval.delivery_guard import require_validated_delivery, snapshot_delivery_bundle
from agent_memory.retrieval.evidence_research_reader import ExtractiveEvidenceReader
from agent_memory.retrieval.analyzer import lexical_terms, query_content_anchors
from agent_memory.retrieval.coverage_plan import _term_key, coverage_plan, explicit_endpoints
from agent_memory.retrieval.minimum_evidence import minimum_evidence
from agent_memory.retrieval.evidence import SourceEvidence
from agent_memory.retrieval.premise_discovery import (
    _context_interval, _update_interval, ranked_evidence,
)
from .v8_asof_probe import visible
from examples.v8_evidence_answer import REVISION
from . import development_retrieval as dev
from .public_retrieval import DATASET_SHA256, sha, stable, timestamp
from .v8_mandatory_plan_audit import SCHEMA as BLIND_SCHEMA
from .v8_reader_delivery import (DEPTH, CANDIDATE_BUDGET, CANDIDATE_LIMITS,
                                ranked, seed, turns, labels, coverage, coordinates)
from .v8_preflight import PROTOCOL_DIR, verify_protocol

SCHEMA = "v8-joint-witness/3"
BUDGET = 256
RANKERS = ("bm25", "role_aware")
ARMS = ("envelope", "joint_rescue")


def development_ids():
    verify_protocol(PROTOCOL_DIR)
    ids = json.loads((PROTOCOL_DIR / "development.case-ids.json").read_text())
    if len(ids) != 50 or len(set(ids)) != 50:
        raise ValueError("unexpected development IDs")
    return set(ids)


class EnvelopePool:
    """Fixed admitted pool; only the internal packing cap differs."""
    requires_delivery_guard = True

    def __init__(self, pool):
        self.pool = pool
        self.arm = "ordinary"
        self.last = None

    def _pack(self, query, current_state, budget):
        if query.scope != self.pool.scope or query.text != self.pool.question or current_state:
            raise ValueError("unexpected fixture query")
        if query.limit != DEPTH:
            raise ValueError("candidate count cap changed")
        packed = pack_memory_bundle(self.pool.scope, self.pool.candidates,
                                    budget=budget, request_id=query.request_id)
        self.last = [m.id for m in packed.bundle.relevant_memories]
        return packed.bundle

    async def retrieve(self, query, current_state):
        return self._pack(query, current_state, BundleBudget())

    async def retrieve_for_evidence(self, query, current_state):
        if self.arm == "ordinary":
            return await self.retrieve(query, current_state)
        if self.arm != "envelope":
            raise ValueError("unknown envelope")
        return self._pack(query, current_state, CANDIDATE_BUDGET)


async def forbidden(*args):
    raise AssertionError("evidence-only replay must not authorize or dispatch a model")


def bind(tokenizer):
    def count_text(text):
        return len(tokenizer(text, truncation=False).input_ids)

    adapter = ExtractiveEvidenceReader(forbidden, count_output=count_text)
    binding = ModelBinding(task="reader", endpoint="local", adapter_id="flan-audit",
                           adapter=adapter, context_tokens=560, max_output_tokens=48,
                           count_mode="exact")
    route = RouteRequest(task="reader", endpoint="local", authorized_ids={"flan-audit"},
                         input_tokens=512, output_tokens=48, min_count_mode="exact")
    runtime = ModelRuntime(ModelRouter([binding]), authorize=forbidden,
                           count_input=lambda b, args: count_text(b.adapter.render(args[0])))
    return runtime, runtime.bind(route), count_text


# Explicit surface slot diagnostic, not semantic independence.
# Unknown subject, implicit references, conditions, and complex questions remain mandatory.
_SUBJECT = r"(?:my|[a-z][a-z0-9-]*['’]s)"
_FIELD = r"[a-z]+(?: [a-z]+){0,3}"
_VALUE = r"[a-z0-9][a-z0-9 -]{0,40}"
_QUESTION = re.compile(rf"what is ({_SUBJECT}) ({_FIELD})\?", re.I)
_ASSERTION = re.compile(rf"user: ({_SUBJECT}) ({_FIELD}) is ({_VALUE})[.]?", re.I)
_UPDATE = re.compile(rf"user: ({_SUBJECT}) ({_FIELD}) changed from ({_VALUE}) to ({_VALUE})[.]?", re.I)
_UNSAFE = re.compile(r"\b(?:not|no|never|unless|except|if|when|before|after|until|only|and|or|but|because|it|they|them|this|that|now|then|previous|current|old|new|same|other|related|as|from|to|is|was|were|are|has|have)\b", re.I)


def slot(text, pattern):
    m = pattern.fullmatch(text.strip())
    if not m:
        return None
    subject, field = (x.casefold().replace("’", "'") for x in m.group(1, 2))
    if _UNSAFE.search(field) or any(_UNSAFE.search(v) for v in m.groups()[2:]):
        return None
    return subject, field


def relation(question, primary, update):
    q = slot(question, _QUESTION)
    p = slot(primary, _ASSERTION)
    u = slot(update, _UPDATE)
    if q is None or q != p or u is None:
        return "unresolved"
    if u == q:
        return "same_slot"
    # Different subjects may be aliases. Same attribute head may be a refinement.
    if u[0] != q[0] or u[1].split()[-1] == q[1].split()[-1]:
        return "unresolved"
    return "different_surface_field"


def slot_binding_plan(question, bundle, diagnostic, packet, count):
    """Only experiment on failed mandatory-update groups, no Reader dispatch.

    Every possible single-update removal is separately measured, without gold,
    as a feasibility ceiling; the actual arm excludes only explicit surface
    field proposals, never unresolved updates or the primary source.
    """
    diagnostic["binding_relations"] = {}
    diagnostic["binding_excluded"] = []
    diagnostic["loo_feasible"] = 0
    diagnostic["loo_trials"] = []
    diagnostic["loo_skipped_primary_update"] = False
    if diagnostic["branch"] != "mandatory_update" or packet.status != "over_budget":
        return None, ()
    rows = bundle.relevant_memories
    terms = {_term_key(t) for t in query_content_anchors(question)}
    updates = {m.id: ref for m in rows if (ref := _update_interval(m, terms))}
    if set(updates) != set(diagnostic["update_ids"]):
        raise ValueError("update set changed")
    primary = next((m for m in rows if m.id in diagnostic["initial_ids"]), rows[0])
    tags = {m.id: relation(question, primary.text, m.text) for m in rows if m.id in updates}
    diagnostic["binding_relations"] = dict(Counter(tags.values()))
    if primary.id in updates:
        diagnostic["loo_skipped_primary_update"] = True
        return None, ()
    anchor = _context_interval(primary, terms)
    if set(diagnostic["mandatory_ids"]) != set(updates) | {primary.id}:
        raise ValueError("mandatory source set changed")
    def premises_without(excluded):
        refs = tuple(ref for k, ref in updates.items() if k not in excluded)
        return tuple(((ref,),) for ref in refs) + (((anchor,),),), refs
    for key in updates:
        premises, _ = premises_without({key})
        trial = minimum_evidence(bundle, question, premises, count_input=count,
                                 input_budget=BUDGET, item_limit=DEPTH)
        diagnostic["loo_feasible"] += int(trial.status == "covered")
        if trial.status == "covered":
            require_primary_and_updates(trial, premises, tuple(v for k, v in updates.items() if k != key))
            diagnostic["loo_trials"].append(dict(
                omitted=key, spans=coordinates(trial.citations),
                tokens=trial.input_tokens, status=trial.status))
        elif trial.citations or trial.prompt or trial.input_tokens:
            raise ValueError("failed trial unexpectedly delivered input")
    excluded = {k for k, tag in tags.items() if tag == "different_surface_field"}
    if not excluded:
        return None, ()
    diagnostic["binding_excluded"] = sorted(excluded)
    return premises_without(excluded)


def require_primary_and_updates(packet, premises, updates):
    if packet.status != "covered":
        return
    citations = packet.citations
    def contains(ref):
        return any(r.source_id == ref.source_id and r.revision == ref.revision
                   and r.source_chars == ref.source_chars
                   and r.span.start <= ref.span.start and r.span.end >= ref.span.end
                   for r in citations)
    if not all(contains(ref) for ref in updates):
        raise ValueError("mandatory update interval lost")
    if not any(all(contains(ref) for ref in option) for option in premises[-1]):
        raise ValueError("primary alternative incomplete")


def joint_witness_plan(question, bundle, diagnostic, baseline, count, *, budget=BUDGET,
                       preserve_baseline=False, rescue_only=False):
    """Bounded whole-event subset search with all detected updates reserved.

    Only question, guarded text and rank are read. Optional whole events must
    hit a query anchor; updates are required even if they do not. Lexical
    group/anchor coverage and rank-discounted independent witnesses are
    proposal scores, not semantic proof. Preserve baseline on equal scores.
    """
    diagnostic["joint_trials"] = 0
    diagnostic["joint_feasible"] = 0
    diagnostic["joint_reason"] = "unchanged"
    if rescue_only and (diagnostic["branch"] != "mandatory_update" or
                        baseline.status != "over_budget" or baseline.citations or baseline.prompt):
        diagnostic["joint_reason"] = "no_empty_mandatory_failure"
        return None, ()
    rows = tuple(bundle.relevant_memories)
    if (not rows or len(rows) > DEPTH or diagnostic["branch"] in
            ("dependent_all", "incomplete_source", "empty_pool")
            or any(m.metadata.get("excerpt") for m in rows)):
        diagnostic["joint_reason"] = "unsupported_pool"
        return None, ()
    terms = {_term_key(t) for t in query_content_anchors(question)}
    if not terms:
        diagnostic["joint_reason"] = "no_anchors"
        return None, ()
    plan = coverage_plan(question, (), explicit_endpoints(question) or (question,))
    ranks = {m.id: i for i, m in enumerate(rows)}
    updates = {m.id: ref for m in rows if (ref := _update_interval(m, terms))}
    if set(updates) != set(diagnostic["update_ids"]):
        raise ValueError("update set changed")
    if len(updates) > DEPTH:
        return None, ()
    whole = {m.id: SourceEvidence.from_quote(m.id, m.text) for m in rows}

    def quality(packet):
        if not packet.prompt:
            return (0, 0, 0)
        witnesses = {}
        groups = set()
        for e in json.loads(packet.prompt)["evidence"]:
            words = set(lexical_terms(e["text"]))
            hits = terms.intersection(map(_term_key, words))
            groups.update(plan.matches(words))
            for term in hits:
                witnesses.setdefault(term, set()).add(e["id"])
        # Capped repeated support; distinct source IDs, not semantic independence.
        strength = sum(sum(DEPTH-ranks[k] for k in sorted(keys, key=ranks.get)[:2])
                       for keys in witnesses.values())
        return (len(groups), len(witnesses), strength)

    def contains_updates(packet):
        return all(any(c.source_id == r.source_id and c.revision == r.revision
                       and c.source_chars == r.source_chars
                       and c.span.start <= r.span.start and c.span.end >= r.span.end
                       for c in packet.citations) for r in updates.values())

    existing = tuple(baseline.citations) if preserve_baseline else ()
    required = tuple(updates.values()) + existing

    def includes_ref(citations, ref):
        return any(c.source_id == ref.source_id and c.revision == ref.revision
                   and c.source_chars == ref.source_chars
                   and c.span.start <= ref.span.start and c.span.end >= ref.span.end
                   for c in citations)

    # In the monotone arm, only add or expand sources. Existing intervals,
    # including disjoint intervals from one source, cannot be discarded.
    optional = [m.id for m in rows
                if terms.intersection(map(_term_key, lexical_terms(m.text)))
                and not (preserve_baseline and includes_ref(existing, whole[m.id]))]
    best = None
    threshold = quality(baseline)
    if rescue_only and not updates:
        return None, ()
    # Only one alternative anchor on an empty mandatory failure: O(DEPTH) trials.
    masks = (1 << i for i in range(len(optional))) if rescue_only else range(1, 1 << len(optional))
    for mask in masks:
        additions = {key: whole[key] for i, key in enumerate(optional) if mask & (1 << i)}
        refs = tuple(dict.fromkeys((*[r for r in required if r.source_id not in additions],
                                    *additions.values())))
        if not refs or len(refs) > 16:
            continue
        premises = ((refs,),)
        diagnostic["joint_trials"] += 1
        trial = minimum_evidence(bundle, question, premises, count_input=count,
                                 input_budget=budget, item_limit=DEPTH)
        if trial.status != "covered":
            continue
        if not contains_updates(trial):
            raise ValueError("joint trial dropped mandatory update")
        if not all(includes_ref(trial.citations, r) for r in existing):
            raise ValueError("joint trial dropped existing evidence")
        diagnostic["joint_feasible"] += 1
        value = quality(trial)
        if value <= threshold:
            continue
        score = (value, -trial.input_tokens, -len(trial.citations))
        if best is None or score > best[0]:
            best = (score, premises, trial)
    if best is None:
        return None, ()
    diagnostic["joint_reason"] = "lexical_gain"
    return best[1], tuple(updates.values())


async def replay(db, query, record, reader, count_text, ranker, *, arms=ARMS):
    if set(query) != {"case_id", "question", "question_date"} or query["case_id"] != record["case_id"]:
        raise ValueError("invalid blind query")
    question = query["question"]
    # turns() checks that nested input records do not contain evaluator labels.
    turns(record)
    rows = ranked(question, record, role_aware=ranker == "role_aware")
    scope = MemoryScope("development", session_id=query["case_id"])
    pool = await seed(db, scope, question, rows)
    pipe = EnvelopePool(pool)
    eligible = {c.item.id: c.item.text for c in pool.candidates}
    sizes = {r.source_id: len(r.text) for r in rows}
    trace = {}
    async with AgentMemory.local(db, scope=scope, recall_pipeline=pipe,
                                 limits=CANDIDATE_LIMITS) as memory:
        original = await memory.recall(question)
        require_validated_delivery(original)
        ordinary_ids = [m.id for m in original.relevant_memories]
        for arm in arms:
            pipe.arm = "envelope" if arm == "joint_rescue" else arm
            # Observe the same actual runtime handoff before the public API call.
            q, bundle, _ = await memory._evidence_candidates(question)
            require_validated_delivery(bundle)
            packed = list(pipe.last)
            guarded = [m.id for m in bundle.relevant_memories]
            if any(m.text != eligible[m.id] for m in bundle.relevant_memories):
                raise ValueError("guarded source body changed")
            if not set(guarded) <= set(packed) <= eligible.keys():
                raise ValueError("non-subset packing transition")
            if arm != "ordinary" and set(packed) != eligible.keys():
                raise ValueError("expanded envelope unexpectedly lost an eligible source")
            diagnostics = {}
            expected = ranked_evidence(
                question, snapshot_delivery_bundle(bundle),
                count_input=reader.evidence_counter(q, BUDGET),
                input_budget=BUDGET, item_limit=DEPTH, diagnostics=diagnostics)
            start = perf_counter()
            packet = await memory.prepare_evidence(question, reader=reader, input_budget=BUDGET)
            elapsed = round(1000 * (perf_counter() - start), 3)
            if packet != expected or pipe.last != packed:
                raise ValueError("public evidence preparation differs from observed native path")
            compact_attempted = False
            if arm == "joint_rescue":
                start = perf_counter()
                premises, updates = joint_witness_plan(
                    question, snapshot_delivery_bundle(bundle), diagnostics, packet,
                    reader.evidence_counter(q, BUDGET), preserve_baseline=True, rescue_only=True)
                elapsed += round(1000 * (perf_counter() - start), 3)
                if premises:
                    compact_attempted = True
                    start = perf_counter()
                    alternative = await memory.prepare_evidence(
                        question, premises, reader=reader, input_budget=BUDGET,
                        item_limit=DEPTH)
                    elapsed += round(1000 * (perf_counter() - start), 3)
                    direct = minimum_evidence(
                        snapshot_delivery_bundle(bundle), question, premises,
                        count_input=reader.evidence_counter(q, BUDGET),
                        input_budget=BUDGET, item_limit=DEPTH)
                    if alternative != direct or pipe.last != packed:
                        raise ValueError("joint plan differs from guarded selection")
                    require_primary_and_updates(alternative, premises, updates)
                    if alternative.status == "covered":
                        from dataclasses import replace
                        # Recheck after the actual guarded public delivery.
                        if not preserves_spans(coordinates(packet.citations),
                                               coordinates(alternative.citations)):
                            raise ValueError("guarded proposal dropped baseline evidence")
                        # Host declaration is an experiment, not semantic proof.
                        packet = replace(alternative, status="partial")
            spans = coordinates(packet.citations)
            if spans:
                rendered = ExtractiveEvidenceReader.render(packet.prompt)
                if (packet.status != "partial" or count_text(rendered) != packet.input_tokens
                        or not 0 < packet.input_tokens <= BUDGET):
                    raise ValueError("actual Reader input budget mismatch")
                evidence = json.loads(packet.prompt)["evidence"]
                if spans != [[e["id"], e["start"], e["end"]] for e in evidence]:
                    raise ValueError("citation coordinates differ from actual prompt")
                for e in evidence:
                    if e["id"] not in guarded or eligible[e["id"]][e["start"]:e["end"]] != e["text"]:
                        raise ValueError("unbound source span")
            elif packet.prompt or packet.input_tokens:
                raise ValueError("empty packet contains input")
            primary = next((m.id for m in bundle.relevant_memories
                            if m.id in diagnostics["initial_ids"]), None) if diagnostics.get("initial_ids") else None
            trace[arm] = dict(packed=packed, guarded=guarded, primary=primary, status=packet.status,
                              branch=diagnostics["branch"], spans=spans,
                              tokens=packet.input_tokens or 0, ms=elapsed,
                              compact_attempted=compact_attempted,
                              joint_trials=diagnostics.get("joint_trials", 0),
                              joint_feasible=diagnostics.get("joint_feasible", 0),
                              joint_reason=diagnostics.get("joint_reason", "baseline"),
                              binding_relations=diagnostics.get("binding_relations", {}),
                              binding_excluded=diagnostics.get("binding_excluded", []),
                              loo_feasible=diagnostics.get("loo_feasible", 0),
                              loo_trials=diagnostics.get("loo_trials", []),
                              loo_skipped_primary_update=diagnostics.get("loo_skipped_primary_update", False),
                              explicit_query=bool(slot(question, _QUESTION)))
        after = await memory.recall(question)
        require_validated_delivery(after)
        if [m.id for m in after.relevant_memories] != ordinary_ids:
            raise ValueError("ordinary recall changed by explicit evidence envelope")
    return dict(ranking=list(sizes.items()), eligible=list(eligible), ordinary=ordinary_ids,
                question_digest=stable(question), source_digests={r.source_id: stable(r.text) for r in rows}, arms=trace)


async def freeze(blind, digest, tokenizer_dir, output):
    if sha(blind) != digest:
        raise ValueError("blind input hash mismatch")
    content = json.loads(blind.read_text())
    expected = development_ids()
    if (content["schema"] != BLIND_SCHEMA or content["dataset"] != DATASET_SHA256
            or len(content["rows"]) != 50
            or {r["query"]["case_id"] for r in content["rows"]} != expected):
        raise ValueError("wrong blind development cohort")
    if (tokenizer_dir / "revision").read_text().strip() != REVISION:
        raise ValueError("wrong tokenizer revision")
    from transformers import AutoTokenizer
    tokenizer = AutoTokenizer.from_pretrained(tokenizer_dir, local_files_only=True)
    runtime, reader, count_text = bind(tokenizer)
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        for index, row in enumerate(content["rows"]):
            q, c = row["query"], row["corpus"]
            c = visible(q, c, {s["source_id"]: s["occurred_at"] for s in c["sessions"]})
            arms = {}
            for ranker in RANKERS:
                arms[ranker] = await replay(Path(tmp) / f"{index}-{ranker}.db",
                                            q, c, reader, count_text, ranker)
            results.append(dict(case_id=q["case_id"], rankers=arms))
            if runtime.receipts:
                raise ValueError("unexpected model receipt")
    tokenizer_hashes = {p.name: sha(p) for p in tokenizer_dir.iterdir() if p.is_file()}
    dev.write_new(output, dict(schema=SCHEMA, data_sha256=DATASET_SHA256, blind_sha256=digest,
                               budget=BUDGET, tokenizer_revision=REVISION, tokenizer_hashes=tokenizer_hashes,
                               model_calls=0, qa_accuracy=None, rows=results))


def preserves_spans(before, after):
    return all(any(k == j and c <= a and b <= d for j, c, d in after)
               for k, a, b in before)


def measure(pool, arm, gold):
    sizes = dict(pool["ranking"])
    eligible, packed, guarded = map(set, (pool["eligible"], arm["packed"], arm["guarded"]))
    if not guarded <= packed <= eligible <= sizes.keys():
        raise ValueError("non-subset frozen transition")
    spans = arm["spans"]
    if (bool(spans) != bool(arm["tokens"]) or not 0 <= arm["tokens"] <= BUDGET
            or any(k not in guarded or not 0 <= a < b <= sizes[k] for k, a, b in spans)):
        raise ValueError("invalid frozen budget or coordinates")
    needed = set(gold)
    cov = coverage(spans, gold)
    return dict(ranked=len(needed & sizes.keys()), eligible=len(needed & eligible),
                packed=len(needed & packed), guarded=len(needed & guarded),
                required=len(needed), **cov, tokens=arm["tokens"],
                packet=int(bool(spans)))


def counterfactual_metrics(pool, baseline, alt, gold):
    """Evaluator-only opportunity audit; never choose a trial for inference."""
    trials = alt["loo_trials"]
    if len(trials) != alt["loo_feasible"] or len({t["omitted"] for t in trials}) != len(trials):
        raise ValueError("counterfactual inventory mismatch")
    base = measure(pool, baseline, gold)
    counts = Counter()
    for trial in trials:
        if (trial["status"] != "covered" or trial["omitted"] not in baseline["guarded"]
                or any(k == trial["omitted"] for k, _, _ in trial["spans"])
                or not trial["spans"] or not 0 < trial["tokens"] <= BUDGET):
            raise ValueError("invalid counterfactual")
        measured = measure(pool, {**baseline, **trial}, gold)
        counts["feasible_trials"] += 1
        counts["omitted_gold_source_trials"] += int(trial["omitted"] in gold)
        counts["full_turn_gain_trials"] += int(measured["full_turns"] > base["full_turns"])
        counts["all_gold_full_trials"] += int(bool(gold) and measured["all_full"])
        counts["all_gold_full_without_gold_omission_trials"] += int(
            bool(gold) and measured["all_full"] and trial["omitted"] not in gold)
    for name in ("full_turn_gain_trials", "all_gold_full_trials",
                 "all_gold_full_without_gold_omission_trials"):
        counts[name.replace("_trials", "_cases")] = int(counts[name] > 0)
    counts["skipped_primary_update"] = int(alt["loo_skipped_primary_update"])
    return dict(counts)


def canonical_gold_family(question, texts, gold, ordered, count_text, budget=BUDGET):
    """Evaluator-only bounded family: skip, full labelled body, or full turn with role.

    Exact Reader tokens for every plan in this *fixed-order* family; not a
    global lower bound on cost or upper bound across all possible renderings.
    No answer text, plan or coordinates are returned to a selector.
    """
    if len(ordered) != len(set(ordered)) or len(ordered) > DEPTH:
        raise ValueError("invalid guarded order")
    options = []
    for key in ordered:
        if key not in gold:
            continue
        a, b = gold[key]
        text = texts[key]
        if not 0 <= a < b <= len(text):
            raise ValueError("invalid oracle label bounds")
        options.append((None, (key, a, b), (key, 0, len(text))))
    best_full = 0
    min_all = None
    tested = 0
    for variant in product(*options):
        spans = [x for x in variant if x is not None]
        if not spans:
            continue
        evidence = [dict(id=k, start=a, end=b, text=texts[k][a:b])
                    for k, a, b in spans]
        tokens = count_text(ExtractiveEvidenceReader.render(json.dumps(
            dict(question=question, evidence=evidence), ensure_ascii=False)))
        if type(tokens) is not int or tokens <= 0:
            raise ValueError("invalid Reader token count")
        tested += 1
        if tokens <= budget:
            best_full = max(best_full, len(spans))
        if len(spans) == len(gold):
            min_all = tokens if min_all is None else min(min_all, tokens)
    return dict(family_max_turns=best_full, family_min_all_tokens=min_all,
                family_plans=tested)


def family_metrics(raw, pool, arm, gold, count_text):
    if stable(raw["question"]) != pool["question_digest"]:
        raise ValueError("question identity mismatch")
    cutoff = timestamp(raw["question_date"])
    texts = {}
    visible_ids = set()
    for s, (date, session) in enumerate(zip(raw["haystack_dates"], raw["haystack_sessions"], strict=True)):
        for i, turn in enumerate(t for t in session if t["role"] in ("user", "assistant")):
            key = f"session-{s:04d}.t{i:04d}"
            if key in gold or key in pool["source_digests"]:
                texts[key] = turn["role"] + ": " + turn["content"]
                if timestamp(date) <= cutoff:
                    visible_ids.add(key)
    sizes = dict(pool["ranking"])
    if (set(sizes) != set(pool["source_digests"])
            or any(k not in visible_ids or len(texts[k]) != n
                   or stable(texts[k]) != pool["source_digests"][k] for k,n in sizes.items())):
        raise ValueError("frozen source identity or visibility mismatch")
    base = measure(pool, arm, gold)
    guarded = arm["guarded"]
    primary = arm["primary"]
    if primary is not None and primary not in guarded:
        raise ValueError("invalid primary identity")
    if not gold:
        return dict(family_abstention=1)
    family = canonical_gold_family(raw["question"], texts, gold, guarded, count_text)
    if base["all_full"]:
        outcome = "native_complete"
    elif not set(gold) <= visible_ids:
        outcome = "time_unavailable"
    elif not set(gold) <= set(sizes):
        outcome = "candidate_missing"
    elif not set(gold) <= set(guarded):
        outcome = "admission_or_guard_missing"
    elif family["family_max_turns"] == len(gold):
        outcome = "canonical_feasible_native_incomplete"
    else:
        outcome = "canonical_family_over_budget"
    return dict(family_answerable=1, **{outcome: 1},
                primary_in_gold=int(primary in gold),
                primary_observed=int(primary is not None),
                family_max_turns=family["family_max_turns"],
                family_plans=family["family_plans"],
                family_all_feasible=int(family["family_max_turns"] == len(gold)),
                # Aggregate counts only, never gold coordinates or plans.
                family_min_all_tokens_sum=family["family_min_all_tokens"] or 0,
                family_all_present=int(family["family_min_all_tokens"] is not None))


def score(frozen, digest, data, output, tokenizer_dir):
    if sha(frozen) != digest or sha(data) != DATASET_SHA256:
        raise ValueError("score identity drift")
    trace = json.loads(frozen.read_text())
    expected = development_ids()
    if (trace["schema"] != SCHEMA or trace["data_sha256"] != DATASET_SHA256
            or trace["budget"] != BUDGET or trace["model_calls"] != 0
            or trace["qa_accuracy"] is not None or trace["tokenizer_revision"] != REVISION
            or len(trace["rows"]) != 50 or {r["case_id"] for r in trace["rows"]} != expected):
        raise ValueError("trace identity drift")
    if (tokenizer_dir / "revision").read_text().strip() != REVISION or {p.name: sha(p) for p in tokenizer_dir.iterdir() if p.is_file()} != trace["tokenizer_hashes"]:
        raise ValueError("evaluator tokenizer drift")
    from transformers import AutoTokenizer
    tokenizer = AutoTokenizer.from_pretrained(tokenizer_dir, local_files_only=True)
    _, _, count_text = bind(tokenizer)
    rows = {r["case_id"]: r for r in trace["rows"]}
    totals = {r: Counter() for r in RANKERS}
    cases = []
    for raw in json.loads(data.read_text()):
        key = "case-" + stable(raw["question_id"])[:24]
        if key not in rows:
            continue
        row = rows.pop(key)
        gold = {} if "_abs" in raw["question_id"] else labels(raw)
        result = {}
        for r, p in row["rankers"].items():
            baseline, alt = (p["arms"][k] for k in ARMS)
            if set(baseline["packed"]) != set(alt["packed"]) or baseline["guarded"] != alt["guarded"]:
                raise ValueError("paired pool drift")
            a, b = measure(p, baseline, gold), measure(p, alt, gold)
            if not preserves_spans(baseline["spans"], alt["spans"]):
                raise ValueError("frozen monotone arm dropped baseline coordinates")
            if b["full_turns"] < a["full_turns"]:
                raise ValueError("monotone span coverage regressed")
            if not alt["compact_attempted"] and (a != b or baseline["status"] != alt["status"]
                                                   or baseline["spans"] != alt["spans"]):
                raise ValueError("unchanged arm drift")
            metrics = dict(cases=1, answerable=int(bool(gold)),
                           mandatory_failure=int(baseline["branch"] == "mandatory_update"
                                                 and baseline["status"] == "over_budget"),
                           attempted=int(alt["compact_attempted"]),
                           joint_trials=alt["joint_trials"], joint_feasible=alt["joint_feasible"],
                           baseline_full=a["full_turns"], joint_full=b["full_turns"],
                           baseline_complete=a["all_full"], joint_complete=b["all_full"],
                           gained=int(bool(gold) and b["all_full"] > a["all_full"]),
                           lost=int(bool(gold) and b["all_full"] < a["all_full"]),
                           packet_gained=max(b["packet"]-a["packet"], 0),
                           packet_lost=max(a["packet"]-b["packet"], 0),
                           baseline_tokens=a["tokens"], joint_tokens=b["tokens"],
                           baseline_ms=baseline["ms"], joint_ms=alt["ms"],
                           **family_metrics(raw, p, baseline, gold, count_text))
            if not gold:
                metrics["abstention_baseline_packet"] = a["packet"]
                metrics["abstention_joint_packet"] = b["packet"]
            totals[r].update(metrics)
            result[r] = metrics
        cases.append(dict(case_id=key, rankers=result))
    if rows or len(cases) != 50 or any(v["answerable"] != 44 for v in totals.values()):
        raise ValueError("incomplete scoring cohort")
    dev.write_new(output, dict(schema=SCHEMA, trace_sha256=digest, totals=totals, cases=cases,
                               qa_accuracy=None, model_calls=0))
    print(json.dumps(totals, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("freeze", "score"))
    for name in ("blind", "tokenizer", "frozen", "data", "output"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--digest", required=True)
    args = parser.parse_args()
    if args.command == "freeze":
        asyncio.run(freeze(args.blind, args.digest, args.tokenizer, args.output))
    else:
        score(args.frozen, args.digest, args.data, args.output, args.tokenizer)


if __name__ == "__main__":
    main()
