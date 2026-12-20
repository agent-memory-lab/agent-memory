"""Causal sensitivity of the evidence envelope; fixed public development only.

Reuse the pinned as-of filter; session time is a receipt-time proxy, not truth
about event validity. Replay only changed histories, no model dispatch. Score
after the blind trace freezes; never export source text or future labels.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
from pathlib import Path
import tempfile

from . import development_retrieval as dev
from .public_retrieval import DATASET_SHA256, sha, stable
from .v8_asof_probe import visible, stress
from .v8_envelope_development_probe import (
    BUDGET, RANKERS, bind, development_ids, measure, replay,
)
from .v8_mandatory_plan_audit import SCHEMA as BLIND_SCHEMA
from .v8_reader_delivery import labels, turns
from examples.v8_evidence_answer import REVISION

SCHEMA = "v8-causal-envelope/1"
ARMS = ("ordinary", "envelope")


async def freeze(blind, digest, tokenizer_dir, output):
    if sha(blind) != digest:
        raise ValueError("blind digest mismatch")
    data = json.loads(blind.read_text())
    if (data["schema"] != BLIND_SCHEMA or data["dataset"] != DATASET_SHA256
            or len(data["rows"]) != 50
            or {r["query"]["case_id"] for r in data["rows"]} != development_ids()):
        raise ValueError("development cohort drift")
    if (tokenizer_dir / "revision").read_text().strip() != REVISION:
        raise ValueError("wrong tokenizer revision")
    from transformers import AutoTokenizer
    tokenizer = AutoTokenizer.from_pretrained(tokenizer_dir, local_files_only=True)
    runtime, reader, count = bind(tokenizer)
    cases = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, row in enumerate(data["rows"]):
            q, corpus = row["query"], row["corpus"]
            all_sources = turns(corpus)
            received = {s["source_id"]: s["occurred_at"] for s in corpus["sessions"]}
            past = visible(q, corpus, received)
            injected, receipt = stress(q, corpus, received)
            if visible(q, injected, receipt) != past:
                raise ValueError("invisible record changed visible input")
            allowed = turns(past)
            removed = sorted(all_sources.keys() - allowed.keys())
            excluded = len(corpus["sessions"]) - len(past["sessions"])
            result = dict(case_id=q["case_id"], excluded_sessions=excluded,
                          removed=removed, rankers={})
            if not excluded:
                if past != corpus:
                    raise ValueError("unchanged corpus differs")
            else:
                for ranker in RANKERS:
                    original = await replay(Path(tmp) / f"{i}-{ranker}-full.db",
                                            q, corpus, reader, count, ranker, arms=ARMS)
                    causal = await replay(Path(tmp) / f"{i}-{ranker}-past.db",
                                          q, past, reader, count, ranker, arms=ARMS)
                    if set(dict(causal["ranking"])) - allowed.keys():
                        raise ValueError("future source in causal ranking")
                    if any(k not in allowed for arm in causal["arms"].values()
                           for k, _, _ in arm["spans"]):
                        raise ValueError("future source delivered")
                    result["rankers"][ranker] = dict(full=original, causal=causal)
            cases.append(result)
            if runtime.receipts:
                raise ValueError("unexpected model receipt")
    dev.write_new(output, dict(schema=SCHEMA, data_sha256=DATASET_SHA256,
                               blind_sha256=digest, budget=BUDGET,
                               tokenizer=REVISION, receipt_proxy="session_time",
                               injected_per_case=2, model_calls=0,
                               qa_accuracy=None, cases=cases))


def score(frozen, digest, data, output):
    if sha(frozen) != digest or sha(data) != DATASET_SHA256:
        raise ValueError("score identity drift")
    trace = json.loads(frozen.read_text())
    if (trace["schema"] != SCHEMA or trace["data_sha256"] != DATASET_SHA256
            or trace["budget"] != BUDGET or trace["model_calls"] != 0
            or trace["tokenizer"] != REVISION or len(trace["cases"]) != 50
            or {r["case_id"] for r in trace["cases"]} != development_ids()):
        raise ValueError("trace identity drift")
    cases = {r["case_id"]: r for r in trace["cases"]}
    totals, results = Counter(), []
    comparisons = {r: {a: Counter() for a in ARMS} for r in RANKERS}
    for raw in json.loads(data.read_text()):
        key = "case-" + stable(raw["question_id"])[:24]
        if key not in cases:
            continue
        row = cases.pop(key)
        gold = {} if "_abs" in raw["question_id"] else labels(raw)
        visible_gold = set(gold) - set(row["removed"])
        fully_visible = bool(gold) and len(visible_gold) == len(gold)
        totals.update(cases=1, answerable=int(bool(gold)),
                      fully_visible=int(fully_visible),
                      changed_history=int(bool(row["excluded_sessions"])),
                      excluded_sessions=row["excluded_sessions"],
                      affected_answerable=int(bool(gold) and bool(row["excluded_sessions"])),
                      affected_visible=int(fully_visible and bool(row["excluded_sessions"])),
                      excluded_gold=len(set(gold) - visible_gold))
        if not row["excluded_sessions"]:
            if row["rankers"] or row["removed"]:
                raise ValueError("unchanged input has replay or removed turns")
            continue
        metrics = {}
        for ranker, pair in row["rankers"].items():
            metrics[ranker] = {}
            for arm in ARMS:
                full, causal = (pair[n]["arms"][arm] for n in ("full", "causal"))
                a, b = (measure(pair[n], p, gold) for n, p in (("full", full), ("causal", causal)))
                m = dict(future_ranked=len(set(dict(pair["full"]["ranking"])) & set(row["removed"])),
                         future_spans=sum(k in row["removed"] for k, _, _ in full["spans"]),
                         future_causal_spans=sum(k in row["removed"] for k, _, _ in causal["spans"]),
                         full_over_budget=int(full["status"] == "over_budget"),
                         causal_over_budget=int(causal["status"] == "over_budget"),
                         full_mandatory_over_budget=int(full["status"] == "over_budget" and full["branch"] == "mandatory_update"),
                         causal_mandatory_over_budget=int(causal["status"] == "over_budget" and causal["branch"] == "mandatory_update"),
                         full_packet=a["packet"], causal_packet=b["packet"],
                         full_tokens=a["tokens"], causal_tokens=b["tokens"],
                         full_complete=a["all_full"], causal_complete=b["all_full"],
                         full_turns=a["full_turns"], causal_turns=b["full_turns"],
                         visible_complete_gained=int(fully_visible and b["all_full"] > a["all_full"]),
                         visible_complete_lost=int(fully_visible and b["all_full"] < a["all_full"]),
                         visible_turns_gained=max(b["full_turns"] - a["full_turns"], 0) if fully_visible else 0,
                         visible_turns_lost=max(a["full_turns"] - b["full_turns"], 0) if fully_visible else 0)
                if m["future_causal_spans"]:
                    raise ValueError("future delivery in scored causal trace")
                comparisons[ranker][arm].update(m)
                metrics[ranker][arm] = m
        results.append(dict(case_id=key, fully_visible=fully_visible, metrics=metrics))
    if cases or totals["cases"] != 50 or totals["answerable"] != 44:
        raise ValueError("incomplete scoring cohort")
    dev.write_new(output, dict(schema=SCHEMA, trace_sha256=digest, totals=totals,
                               comparisons=comparisons, cases=results,
                               qa_accuracy=None, model_calls=0))
    print(json.dumps(dict(totals=totals, comparisons=comparisons), sort_keys=True))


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
