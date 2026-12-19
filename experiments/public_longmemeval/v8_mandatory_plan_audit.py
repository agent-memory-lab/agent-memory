"""Development-only counterfactual of mandatory update packing.

Freeze the candidate pool and each primary's exact coordinates before varying
the budget. Do not treat different primary events as semantically equivalent.
No model dispatch, answer labels, policy change or external publication.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
import json
from pathlib import Path
import tempfile

from agent_memory import AgentMemory, MemoryScope
from agent_memory.retrieval.analyzer import query_content_anchors
from agent_memory.retrieval.coverage_plan import _term_key
from agent_memory.retrieval.evidence import MAX_SOURCE_WINDOW_CHARS, SourceSpan
from agent_memory.retrieval.evidence_research_reader import ExtractiveEvidenceReader
from agent_memory.retrieval.minimum_evidence import _sources, minimum_evidence
from agent_memory.retrieval.premise_discovery import (
    _BOUNDARY, _CHANGE, _DEPENDENT, _QUALIFIED, _context_interval, _parts,
    _update_interval, ranked_evidence,
)
from examples.v8_evidence_answer import REVISION
from . import development_retrieval as dev
from .public_retrieval import DATASET_SHA256, sha
from .v8_reader_delivery import BUDGETS, DEPTH, CANDIDATE_LIMITS, ranked, seed, turns
from .v8_preflight import PROTOCOL_DIR, verify_protocol

SCHEMA = "v8-fixed-mandatory-plan-audit/2"


def prepare(prepared, output):
    """Extract only the pinned development inputs; never copy evaluator labels."""
    verify_protocol(PROTOCOL_DIR)
    selected, digest = dev.pinned_inputs(prepared)
    queries = dev.read_selected(prepared / "queries.jsonl", selected)
    corpus = dev.read_selected(prepared / "corpus.jsonl", selected)
    for key in selected:
        if set(queries[key]) != {"case_id", "question", "question_date"}:
            raise ValueError("invalid blind query")
        turns(corpus[key])
    dev.write_new(output, dict(schema=SCHEMA, dataset=DATASET_SHA256,
                               prepared_manifest=digest,
                               rows=[dict(query=queries[key], corpus=corpus[key])
                                     for key in sorted(selected)]))


def split_update(item, ref, terms):
    """Diagnostic only: keep detected markers, anchor/context parts and endpoints.

    Interior gaps can still carry implicit antecedents. This is not a proof of
    semantic sufficiency and must never be used to dispatch a Reader.
    """
    text = item.text
    lo, hi = ref.span.start, ref.span.end
    anchors = _parts(text, terms)
    boundaries = sorted({lo, hi, *(m.end() for m in _BOUNDARY.finditer(text)
                                   if lo < m.end() < hi)})
    kept = []
    pairs = list(zip(boundaries, boundaries[1:]))
    for i, (start, end) in enumerate(pairs):
        part = text[start:end]
        if (i == 0 or i == len(pairs) - 1 or _CHANGE.search(part)
                or _QUALIFIED.search(part) or _DEPENDENT.match(part.strip())
                or any(s.start < end and s.end > start for s in anchors)):
            if kept and kept[-1].end == start:
                start = kept.pop().start
            kept.append(SourceSpan(start, end))
    return tuple(replace(ref, span=span) for span in kept)


def split_plan(question, bundle, primary, updates, terms, count_input, item_limit):
    """Hold the non-update primary fixed; change only update span representation."""
    if primary.id in updates:
        return None
    refs = [_context_interval(primary, terms)]
    for item in bundle.relevant_memories:
        if item.id in updates:
            refs.extend(split_update(item, updates[item.id], terms))
    if len(refs) > 16:
        return dict(status="search_limit", tokens=None, spans=[], removed_chars=None)
    packet = minimum_evidence(
        bundle, question, ((tuple(refs),),), count_input=count_input,
        input_budget=2**31-1, item_limit=item_limit,
    )
    spans = [[r.source_id, r.span.start, r.span.end] for r in packet.citations]
    if packet.status == "covered":
        if any(not any(k == ref.source_id and lo <= ref.span.start
                       and hi >= ref.span.end for k, lo, hi in spans) for ref in refs):
            raise ValueError("detected update span lost")
    removed = sum(r.span.end - r.span.start for r in updates.values()) - sum(
        r.span.end - r.span.start for r in refs[1:])
    return dict(status=packet.status, tokens=packet.input_tokens, spans=spans,
                removed_chars=removed)


def fixed_plans(question, bundle, count_input, item_limit=DEPTH):
    """Measure each rank's mandatory plan once, with all detected update intervals.

    A feasible plan with a different primary is only a counterfactual, not
    evidence that substitution is valid. Dependent-all is never relaxed.
    """
    _sources(bundle)
    rows = bundle.relevant_memories
    if any(m.metadata.get("excerpt") for m in rows):
        raise ValueError("whole events required")
    if any(_DEPENDENT.match(m.text.strip()) for m in rows):
        return {"dependent": True, "updates": [], "plans": []}
    terms = {_term_key(t) for t in query_content_anchors(question)}
    updates = {m.id: ref for m in rows if (ref := _update_interval(m, terms))}
    plans = []
    if updates:
        for primary in rows:
            anchor = _context_interval(primary, terms)
            if primary.id in updates:
                linked = updates[primary.id].span
                anchor = replace(anchor, span=SourceSpan(min(anchor.span.start, linked.start),
                                                         max(anchor.span.end, linked.end)))
            reserved = {**updates, primary.id: anchor}
            packet = minimum_evidence(
                bundle, question, ((tuple(reserved.values()),),),
                count_input=count_input, input_budget=2**31-1, item_limit=item_limit,
            )
            spans = [[r.source_id, r.span.start, r.span.end] for r in packet.citations]
            if packet.status == "covered":
                for key, ref in reserved.items():
                    if not any(k == key and lo <= ref.span.start and hi >= ref.span.end
                               for k, lo, hi in spans):
                        raise ValueError("mandatory interval lost")
            plans.append(dict(primary=primary.id, primary_is_update=primary.id in updates,
                              status=packet.status, tokens=packet.input_tokens, spans=spans,
                              split_update_plan=split_plan(question, bundle, primary, updates,
                                                           terms, count_input, item_limit)))
    return dict(dependent=False, updates=list(updates), plans=plans)


def compare(question, bundle, count_input, budgets=BUDGETS, item_limit=DEPTH):
    fixed = fixed_plans(question, bundle, count_input, item_limit)
    plans = {p["primary"]: p for p in fixed["plans"]}
    rows = bundle.relevant_memories
    results = {}
    for budget in budgets:
        diagnostic = {}
        packet = ranked_evidence(question, bundle, count_input=count_input,
                                 input_budget=budget, item_limit=item_limit,
                                 diagnostics=diagnostic)
        primary = None
        if diagnostic["branch"] == "mandatory_update":
            primary = next((m.id for m in rows if m.id in diagnostic["initial_ids"]), rows[0].id)
            plan = plans[primary]
            if (diagnostic["mandatory_tokens"] != plan["tokens"]
                    and diagnostic["mandatory_status"] != "item_limit"):
                # A failed budgeted packet has no tokens; the diagnostic counted
                # the mandatory plan before rejecting it.
                raise ValueError("fixed plan differs from actual mandatory rendering")
        feasible = [p["primary"] for p in fixed["plans"]
                    if not p["primary_is_update"] and p["status"] == "covered"
                    and p["tokens"] <= budget]
        split = plans[primary]["split_update_plan"] if primary is not None else None
        results[str(budget)] = dict(branch=diagnostic["branch"], status=packet.status,
                                    primary=primary, mandatory_tokens=diagnostic["mandatory_tokens"],
                                    feasible_distinct_primary=feasible,
                                    fixed_primary_split=split,
                                    fixed_primary_split_feasible=bool(split and split["status"] == "covered"
                                                                      and split["tokens"] <= budget))
    return {**fixed, "budgets": results}


async def audit(blind, expected_sha, tokenizer_dir, output):
    from transformers import AutoTokenizer
    if sha(blind) != expected_sha:
        raise ValueError("development input digest mismatch")
    if (tokenizer_dir / "revision").read_text().strip() != REVISION:
        raise ValueError("unexpected tokenizer revision")
    tokenizer = AutoTokenizer.from_pretrained(tokenizer_dir, local_files_only=True)

    def count(prompt):
        return len(tokenizer(ExtractiveEvidenceReader.render(prompt), truncation=False).input_ids)

    data = json.loads(blind.read_text(encoding="utf-8"))
    if data["schema"] != SCHEMA or data["dataset"] != DATASET_SHA256:
        raise ValueError("unexpected blind cohort")
    rows = data["rows"]
    keys = [r["query"]["case_id"] for r in rows]
    if len(keys) != 50 or keys != sorted(set(keys)):
        raise ValueError("expected 50 distinct sorted development cases")
    result = []
    with tempfile.TemporaryDirectory() as root:
        for row in rows:
            q, record = row["query"], row["corpus"]
            if set(q) != {"case_id", "question", "question_date"} or q["case_id"] != record["case_id"]:
                raise ValueError("invalid blind input")
            question, key = q["question"], q["case_id"]
            ranked_rows = ranked(question, record)
            scope = MemoryScope("development", session_id=key)
            db = Path(root) / (key + ".db")
            pipeline = await seed(db, scope, question, ranked_rows)
            async with AgentMemory.local(db, scope=scope, recall_pipeline=pipeline,
                                         limits=CANDIDATE_LIMITS) as memory:
                bundle = await memory.recall(question)
                if {m.id: m.text for m in bundle.relevant_memories} != {
                    r.source_id: r.text for r in ranked_rows if len(r.text) <= MAX_SOURCE_WINDOW_CHARS
                }:
                    raise ValueError("native candidate pool drift")
                result.append(dict(case_id=key, **compare(question, bundle, count)))
    summary = {}
    for b in BUDGETS:
        traces = [r["budgets"][str(b)] for r in result]
        failed = [r for r in traces if r["branch"] == "mandatory_update" and r["status"] == "over_budget"]
        summary[str(b)] = dict(mandatory_failures=len(failed),
                               counterfactual_feasible=sum(bool(r["feasible_distinct_primary"]) for r in failed),
                               split_same_primary_feasible=sum(r["fixed_primary_split_feasible"] for r in failed))
    dev.write_new(output, dict(schema=SCHEMA, dataset=DATASET_SHA256, blind_sha256=expected_sha,
                               tokenizer=REVISION, summary=summary, cases=result,
                               model_calls=0, labels_used=False, answer_accuracy=None))
    print(json.dumps(summary, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("prepare", "audit"))
    parser.add_argument("--prepared", type=Path)
    parser.add_argument("--blind", type=Path)
    parser.add_argument("--blind-sha256")
    parser.add_argument("--tokenizer", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.stage == "prepare":
        prepare(args.prepared, args.output)
    else:
        asyncio.run(audit(args.blind, args.blind_sha256, args.tokenizer, args.output))


if __name__ == "__main__":
    main()
