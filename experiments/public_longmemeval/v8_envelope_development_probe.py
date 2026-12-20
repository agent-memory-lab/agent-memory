"""Development-only fixed-pool evidence-envelope / primary-compaction ablation.

Compare two intermediate packing envelopes with an identical ranked source pool
and real FLAN Reader rendering/Tokenizer. Labels enter only the frozen scorer.
Full-turn coverage is a proxy, not semantic QA or evidence sufficiency.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
from pathlib import Path
import tempfile
from time import perf_counter

from agent_memory import AgentMemory, MemoryScope
from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from agent_memory.retrieval.bundle import BundleBudget, pack_memory_bundle
from agent_memory.retrieval.delivery_guard import require_validated_delivery, snapshot_delivery_bundle
from agent_memory.retrieval.evidence_research_reader import ExtractiveEvidenceReader
from agent_memory.retrieval.analyzer import query_content_anchors
from agent_memory.retrieval.coverage_plan import _term_key
from agent_memory.retrieval.minimum_evidence import minimum_evidence
from agent_memory.retrieval.premise_discovery import (
    _context_interval, _update_interval, ranked_evidence,
)
from .v8_mandatory_plan_audit import split_update
from examples.v8_evidence_answer import REVISION
from . import development_retrieval as dev
from .public_retrieval import DATASET_SHA256, sha, stable
from .v8_mandatory_plan_audit import SCHEMA as BLIND_SCHEMA
from .v8_reader_delivery import (DEPTH, CANDIDATE_BUDGET, CANDIDATE_LIMITS,
                                ranked, seed, turns, labels, coverage, coordinates)
from .v8_preflight import PROTOCOL_DIR, verify_protocol

SCHEMA = "v8-envelope-development/2"
BUDGET = 256
RANKERS = ("bm25", "role_aware")
ARMS = ("ordinary", "envelope", "primary_compact")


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


def primary_compact_plan(question, bundle, diagnostic, packet):
    """Diagnostic only. Preserve every detected update interval and primary ID.

    The alternative drops only gaps between detected primary spans. Missing
    implicit antecedents remain possible, so no Reader dispatch is authorized.
    Never relax dependent_all, substitute another primary or drop an update.
    """
    if diagnostic["branch"] != "mandatory_update" or packet.status != "over_budget":
        return None, ()
    rows = bundle.relevant_memories
    terms = {_term_key(t) for t in query_content_anchors(question)}
    updates = {m.id: ref for m in rows if (ref := _update_interval(m, terms))}
    if set(updates) != set(diagnostic["update_ids"]):
        raise ValueError("update set changed")
    primary = next((m for m in rows if m.id in diagnostic["initial_ids"]), rows[0])
    if primary.id in updates:
        return None, ()
    anchor = _context_interval(primary, terms)
    compact = split_update(primary, anchor, terms)
    if (len(compact) < 2 or sum(r.span.end - r.span.start for r in compact)
            >= anchor.span.end - anchor.span.start or len(compact) + len(updates) > DEPTH):
        return None, ()
    if {r.source_id for r in compact} != {primary.id}:
        raise ValueError("primary substituted")
    if set(diagnostic["mandatory_ids"]) != set(updates) | {primary.id}:
        raise ValueError("mandatory source set changed")
    refs = tuple(updates.values())
    # One premise per immutable update; one primary premise with exact
    # contiguous or fragmented alternatives. No update may be omitted.
    premises = tuple(((ref,),) for ref in refs) + (((anchor,), compact),)
    return premises, refs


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
            pipe.arm = "envelope" if arm == "primary_compact" else arm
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
            if arm == "primary_compact":
                premises, updates = primary_compact_plan(
                    question, snapshot_delivery_bundle(bundle), diagnostics, packet)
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
                        raise ValueError("compact plan differs from guarded selection")
                    require_primary_and_updates(alternative, premises, updates)
                    if alternative.status == "covered":
                        from dataclasses import replace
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
            trace[arm] = dict(packed=packed, guarded=guarded, status=packet.status,
                              branch=diagnostics["branch"], spans=spans,
                              tokens=packet.input_tokens or 0, ms=elapsed,
                              compact_attempted=compact_attempted)
        after = await memory.recall(question)
        require_validated_delivery(after)
        if [m.id for m in after.relevant_memories] != ordinary_ids:
            raise ValueError("ordinary recall changed by explicit evidence envelope")
    return dict(ranking=list(sizes.items()), eligible=list(eligible), ordinary=ordinary_ids, arms=trace)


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


def score(frozen, digest, data, output):
    if sha(frozen) != digest or sha(data) != DATASET_SHA256:
        raise ValueError("frozen trace or evaluator data hash mismatch")
    trace = json.loads(frozen.read_text())
    expected = development_ids()
    if (trace["schema"] != SCHEMA or trace["data_sha256"] != DATASET_SHA256
            or trace["budget"] != BUDGET or trace["model_calls"] != 0
            or trace["qa_accuracy"] is not None or len(trace["rows"]) != 50
            or {r["case_id"] for r in trace["rows"]} != expected):
        raise ValueError("unexpected trace or cohort")
    by_case = {r["case_id"]: r for r in trace["rows"]}
    totals = {r: {a: Counter() for a in ARMS} for r in RANKERS}
    paired = {r: Counter() for r in RANKERS}
    compact_paired = {r: Counter() for r in RANKERS}
    cases, unscored = [], 0
    for raw in json.loads(data.read_text()):
        key = "case-" + stable(raw["question_id"])[:24]
        if key not in by_case:
            continue
        row = by_case.pop(key)
        gold = labels(raw)
        if "_abs" in raw["question_id"] or not gold:
            unscored += 1
            continue
        out = {}
        if set(row["rankers"]) != set(RANKERS):
            raise ValueError("wrong rankers")
        for r in RANKERS:
            pool = row["rankers"][r]
            if set(pool["arms"]) != set(ARMS):
                raise ValueError("wrong arms")
            metrics = {a: measure(pool, pool["arms"][a], gold) for a in ARMS}
            for a, m in metrics.items():
                totals[r][a].update(m)
            left, right = metrics["ordinary"], metrics["envelope"]
            paired[r].update(
                gained=int(right["all_full"] > left["all_full"]),
                lost=int(right["all_full"] < left["all_full"]),
                full_turns_gained=max(right["full_turns"] - left["full_turns"], 0),
                full_turns_lost=max(left["full_turns"] - right["full_turns"], 0))
            compact = metrics["primary_compact"]
            compact_paired[r].update(
                attempted=int(pool["arms"]["primary_compact"]["compact_attempted"]),
                packet_gained=max(compact["packet"] - right["packet"], 0),
                packet_lost=max(right["packet"] - compact["packet"], 0),
                gained=int(compact["all_full"] > right["all_full"]),
                lost=int(compact["all_full"] < right["all_full"]),
                full_turns_gained=max(compact["full_turns"] - right["full_turns"], 0),
                full_turns_lost=max(right["full_turns"] - compact["full_turns"], 0))
            out[r] = metrics
        cases.append(dict(case_id=key, rankers=out))
    if by_case or len(cases) != 44 or unscored != 6:
        raise ValueError("development evaluation incomplete")
    dev.write_new(output, dict(schema=SCHEMA, trace_sha256=digest, scored=len(cases), unscored=unscored,
                               totals=totals, paired=paired, compact_paired=compact_paired, cases=cases, qa_accuracy=None, model_calls=0))
    print(json.dumps(dict(totals=totals, paired=paired, compact_paired=compact_paired), sort_keys=True))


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
        score(args.frozen, args.digest, args.data, args.output)


if __name__ == "__main__":
    main()
