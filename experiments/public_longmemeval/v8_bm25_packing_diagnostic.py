"""Reconstruct the completed causal BM25 plan without E5 or answer generation.

Only a matching anonymous projection of the completed run permits comparison.
Run blind before acquiring evaluator data; score after the new trace is sealed.
The independent oracle tests complete original turns, not semantic sufficiency.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from . import v8_native_e5_causal_qa as qa
from .v8_candidate_depth import MAX_CHARS
from .v8_exact_turn_feasibility import exact_turn_ceiling, classify_delivery
from .v8_reader_delivery import turns

SCHEMA = "v8-causal-bm25-packing-diagnostic/1"
PREVIOUS_PROJECTION = "334b745819dc4e6d34593e805a005927cba7cfeba97652f85ab1b7b6a7cfd561"
PREVIOUS_REPORT = "a0b06c95c4879bf93cdc1d39e6529ee87d61ec5bcb5e04baea7df0e85c12c2e5"


def ids_for(query, record):
    return [k for k, size in qa.ranked_turns(query["question"], record)[:qa.DEPTH]
            if size <= MAX_CHARS]


async def plan(prepared, model_dir):
    from agent_memory.retrieval import premise_discovery
    pins, cases = qa.inputs(prepared)
    count, _, usage = qa.load_reader(model_dir)
    original = premise_discovery.ranked_evidence
    rows = []
    for query, record in cases:
        ids = ids_for(query, record)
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
        rows.append(dict(case_id=query["case_id"], ids=ids, spans=spans, status=status,
                         input=count(rendered) if rendered is not None else 0,
                         diagnostics=dict(branch=info.get("branch", "empty_pool"),
                            mandatory_status=info.get("mandatory_status"),
                            mandatory_tokens=info.get("mandatory_tokens"),
                            dependent_count=len(info.get("dependent_ids", [])),
                            update_count=len(info.get("update_ids", [])),
                            mandatory_count=len(info.get("mandatory_ids", [])))))
    if any(usage.values()) or len(rows) != 50:
        raise ValueError("unexpected generation or development cohort")
    return dict(schema=SCHEMA, inputs=pins, reader_revision=qa.READER_REV,
                packer_sha=qa.PACKER_SHA, rows=rows)


def score(prepared, frozen, digest, data, model_dir):
    if qa.sha(frozen) != digest or qa.sha(data) != qa.DATASET_SHA256:
        raise ValueError("plan or dataset identity drift")
    artifact = json.loads(frozen.read_text())
    pins, cases = qa.inputs(prepared)
    if (artifact["schema"] != SCHEMA or artifact["inputs"] != pins
            or artifact["reader_revision"] != qa.READER_REV
            or artifact["packer_sha"] != qa.PACKER_SHA
            or len(artifact["rows"]) != len(cases)):
        raise ValueError("frozen plan identity drift")
    count, _, usage = qa.load_reader(model_dir)
    mapped = {}
    for (query, record), row in zip(cases, artifact["rows"], strict=True):
        key = query["case_id"]
        ids = ids_for(query, record)
        if row["case_id"] != key or row["ids"] != ids:
            raise ValueError("causal BM25 pool drift")
        source = turns(record)
        if any(k not in ids for k, _, _ in row["spans"]):
            raise ValueError("span outside candidate pool")
        if row["spans"]:
            rendered = qa.packet_text(query["question"], query["question_date"],
                                      row["spans"], source)
            if row["status"] != "ready" or not 0 < count(rendered) == row["input"] <= qa.INPUT:
                raise ValueError("exact prompt count drift")
        elif row["input"] or row["status"] == "ready":
            raise ValueError("invalid empty plan")
        mapped[key] = (query, source, row)
    projection, report = [], []
    for raw in json.loads(data.read_text()):
        key = "case-" + qa.stable(raw["question_id"])[:24]
        if key not in mapped:
            continue
        query, source, row = mapped.pop(key)
        required, unusable = qa.labelled_turn_ids(raw)
        abstain = "_abs" in raw["question_id"]
        visible = bool(required) and required <= set(source) and not unusable
        ids = set(row["ids"])
        sent = {k for k, _, _ in row["spans"]}
        full = {k for k, a, b in row["spans"] if a == 0 and b == len(source[k].text)}
        called = bool(row["input"])
        # Exact projection of the prior completed QA report's planning fields.
        projection.append([key, abstain, visible, len(required),
                           len(required & ids), int(bool(required) and required <= ids),
                           len(required & sent), int(bool(required) and required <= sent),
                           len(required & full), int(bool(required) and required <= full),
                           int(called), row["input"]])
        result = dict(case_id=key, category=raw["question_type"],
                      diagnostics=row["diagnostics"], status=row["status"], input=row["input"])
        if abstain:
            result["outcome"] = "abstention_case"
        elif not visible:
            result["outcome"] = "unavailable_history_or_unusable_label"
        else:
            ordered = tuple(sorted(ids, key=lambda k: (source[k].occurred_at, k)))
            def measure(subset):
                try:
                    rendered = qa.packet_text(query["question"], query["question_date"],
                            [(k, 0, len(source[k].text)) for k in subset], source)
                except ValueError as exc:
                    if str(exc) != "reserved control token in prompt":
                        raise
                    return None
                return count(rendered)
            ceiling = exact_turn_ceiling(ordered, frozenset(required), measure, budget=qa.INPUT)
            result["ceiling"] = ceiling
            result["outcome"] = classify_delivery(ceiling,
                full_complete=required <= full, reader_called=called)
        report.append(result)
    if mapped or len(report) != 50 or any(usage.values()):
        raise ValueError("evaluation cohort or generation drift")
    encoded = json.dumps(sorted(projection), separators=(",", ":"), ensure_ascii=False).encode()
    projection_digest = hashlib.sha256(encoded).hexdigest()
    if projection_digest != PREVIOUS_PROJECTION:
        raise ValueError("completed causal BM25 plan not reproduced: " + projection_digest)
    return dict(schema=SCHEMA, previous_report_sha256=PREVIOUS_REPORT,
                reproduced_projection_sha256=projection_digest, frozen_plan_sha256=digest,
                cases=sorted(report, key=lambda r: r["case_id"]),
                outcomes=dict(Counter(r["outcome"] for r in report)),
                branches=dict(Counter(r["diagnostics"]["branch"] for r in report)),
                reader_generation_calls=0, embedding_calls=0, qa_semantic_accuracy=None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "score"))
    for name in ("prepared", "model", "output", "data", "frozen"):
        parser.add_argument("--"+name, type=Path, required=name in ("prepared","model","output"))
    parser.add_argument("--digest")
    args = parser.parse_args()
    result = (asyncio.run(plan(args.prepared,args.model)) if args.command=="plan"
              else score(args.prepared,args.frozen,args.digest,args.data,args.model))
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(result,f,sort_keys=True,allow_nan=False)
        f.write("\n")
    print("PACKING_DIAGNOSTIC_SHA", qa.sha(args.output), flush=True)


if __name__ == "__main__":
    main()
