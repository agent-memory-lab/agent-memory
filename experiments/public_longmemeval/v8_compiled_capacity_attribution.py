"""Tokenizer-only attribution of the failed mandatory-source rescue.

No label access during planning; no Reader generation. Enumerate the exact
same whole/fragment alternatives, changing only the span-count cap. A source
hit or a feasible packet is not a proof of semantic sufficiency.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from itertools import product
import json
from pathlib import Path
from unittest.mock import patch

from . import v8_native_e5_causal_qa as qa
from . import v8_bm25_packing_diagnostic as diagnostic
from . import v8_compiled_mandatory_recovery as recovery
from .v8_reader_delivery import turns


def measure_group(question, date, source, mandatory, count, *, item_limit=8, budget=256):
    if not mandatory or len(mandatory) > 8 or len(set(mandatory)) != len(mandatory):
        raise ValueError("invalid mandatory group")
    keys = sorted(mandatory, key=lambda k: (source[k].occurred_at, k))
    options = []
    for k in keys:
        text = source[k].text
        whole = ((k, 0, len(text)),)
        compact = tuple((k, a, b) for a, b in recovery.extract_intervals(text, question))
        options.append((whole,) if compact == whole else (whole, compact))
    whole = tuple(s for opts in options for s in opts[0])
    render = lambda spans: recovery.compiled_text(question, date, spans, source)
    whole_tokens = count(render(whole))
    best = capped = None
    feasible = capped_feasible = combinations = 0
    for choice in product(*options):
        spans = tuple(s for part in choice for s in part)
        tokens = count(render(spans))
        if not isinstance(tokens, int) or tokens <= 0:
            raise ValueError("invalid token count")
        key = (tokens, len(spans))
        combinations += 1
        best = key if best is None else min(best, key)
        feasible += int(tokens <= budget)
        if len(spans) <= item_limit:
            capped = key if capped is None else min(capped, key)
            capped_feasible += int(tokens <= budget)
    if capped is None or combinations > 256:
        raise ValueError("invalid exhaustive search")
    return dict(sources=len(keys), compressible=sum(len(o) > 1 for o in options),
                combinations=combinations, whole_tokens=whole_tokens,
                min_tokens=best[0], min_spans=best[1],
                capped_min_tokens=capped[0], capped_min_spans=capped[1],
                feasible=feasible, capped_feasible=capped_feasible,
                empty_prompt_tokens=count(qa.render(question, date, [])))


async def plan(prepared, model_dir):
    from agent_memory.retrieval import premise_discovery
    pins, cases = qa.inputs(prepared)
    count, _, usage = qa.load_reader(model_dir)
    original = premise_discovery.ranked_evidence
    rows = []
    for query, record in cases:
        ids = diagnostic.ids_for(query, record)
        observed = []
        def inspect(*args, **kwargs):
            info = {}
            packet = original(*args, **kwargs, diagnostics=info)
            observed.append(info)
            return packet
        with patch.object(premise_discovery, "ranked_evidence", inspect):
            spans, rendered, status = await qa.pack(query, record, ids, count)
        if len(observed) != int(bool(ids)):
            raise ValueError("unexpected packing call")
        info = observed[0] if observed else {}
        result = None
        if status == "over_budget" and info.get("branch") == "mandatory_update":
            result = measure_group(query["question"], query["question_date"], turns(record),
                                   tuple(info["mandatory_ids"]), count,
                                   item_limit=qa.DEPTH, budget=qa.INPUT)
            # Previous rescue used the same alternatives and span cap. Any
            # feasible capped result signals a discrepancy, not an accepted fix.
        rows.append(dict(case_id=query["case_id"], ids=ids, spans=spans, status=status,
                         input=count(rendered) if rendered is not None else 0,
                         diagnostics=dict(branch=info.get("branch", "empty_pool"),
                            mandatory_status=info.get("mandatory_status"),
                            mandatory_tokens=info.get("mandatory_tokens"),
                            dependent_count=len(info.get("dependent_ids", [])),
                            update_count=len(info.get("update_ids", [])),
                            mandatory_count=len(info.get("mandatory_ids", []))),
                         attribution=result))
    if any(usage.values()) or len(rows) != 50:
        raise ValueError("unexpected generation or development cohort")
    if sum(r["attribution"] is not None for r in rows) != 29:
        raise ValueError("rescue cohort changed")
    return dict(schema=diagnostic.SCHEMA, inputs=pins, reader_revision=qa.READER_REV,
                packer_sha=qa.PACKER_SHA, rows=rows)


def score(prepared, frozen, digest, data, model_dir):
    baseline = diagnostic.score(prepared, frozen, digest, data, model_dir)
    trace = json.loads(frozen.read_text())
    rows = {r["case_id"]: r["attribution"] for r in trace["rows"] if r["attribution"] is not None}
    cases = []
    counts = Counter()
    for b in baseline["cases"]:
        if b["case_id"] not in rows:
            continue
        r = rows.pop(b["case_id"])
        outcome = ("capped_feasible_discrepancy" if r["capped_feasible"] else
                   "span_cap_only" if r["feasible"] else "still_over_tokens")
        counts[outcome] += 1
        cases.append(dict(case_id=b["case_id"], category=b["category"],
                          baseline_outcome=b["outcome"], outcome=outcome, **r))
    if rows or len(cases) != 29:
        raise ValueError("attribution cohort drift")
    return dict(schema="v8-compiled-capacity-attribution/1", cases=cases,
                outcomes=dict(counts), baseline_projection=baseline["reproduced_projection_sha256"],
                frozen_sha=digest, reader_generation_calls=0, embedding_calls=0,
                qa_semantic_accuracy=None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "score"))
    for name in ("prepared", "model", "output", "data", "frozen"):
        parser.add_argument("--"+name, type=Path, required=name in ("prepared", "model", "output"))
    parser.add_argument("--digest")
    a = parser.parse_args()
    result = (asyncio.run(plan(a.prepared, a.model)) if a.command == "plan"
              else score(a.prepared, a.frozen, a.digest, a.data, a.model))
    with a.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, sort_keys=True, allow_nan=False)
        f.write("\n")
    print("CAPACITY_TRACE_SHA", qa.sha(a.output), flush=True)


if __name__ == "__main__":
    main()
