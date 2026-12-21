"""Audit loss between frozen all-role BM25 ranks, packing, and native SQLite guard.

Explicit expanded candidate budgets here are diagnostic-only, never Reader input.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import json
from pathlib import Path
import tempfile

from agent_memory import AgentMemory, MemoryScope
from agent_memory.domain import MemoryEvent, MemoryItem, MemoryKind
from agent_memory.retrieval.bundle import BundleBudget, pack_memory_bundle
from agent_memory.retrieval.delivery_guard import require_validated_delivery
from agent_memory.retrieval.evidence import MAX_SOURCE_WINDOW_CHARS
from agent_memory.retrieval.fusion import FusedCandidate
from agent_memory.runtime import MemoryLimits
from agent_memory.sqlite import SQLiteMemoryRepository

from .public_retrieval import DATASET_SHA256, sha, stable
from .v8_candidate_depth import DEPTHS, MAX_CHARS, _read_selected, freeze, labelled_turn_ids

SCHEMA = "v8-native-candidate-loss/1"
ARMS = ("default8", "candidate8", "candidate16", "candidate32", "candidate64")


class AuditPool:
    requires_delivery_guard = True

    def __init__(self, scope, question, candidates):
        self.scope, self.question, self.candidates = scope, question, candidates
        self.arm = "default8"
        self.last = None

    async def retrieve(self, query, current_state):
        if query.scope != self.scope or query.text != self.question or current_state:
            raise ValueError("unexpected fixture query")
        depth = 8 if self.arm == "default8" else int(self.arm.removeprefix("candidate"))
        selected = [row for row in self.candidates if row.method_ranks[0][1] <= depth]
        budget = (BundleBudget() if self.arm == "default8" else BundleBudget(
            max_items=depth, max_characters=depth * MAX_CHARS, max_tokens=depth * MAX_CHARS))
        packed = pack_memory_bundle(self.scope, selected, budget=budget, request_id=query.request_id)
        self.last = {"committed": [row.item.id for row in selected],
                     "packed": [row.id for row in packed.bundle.relevant_memories],
                     "dropped_items": packed.trace.dropped_item_budget,
                     "dropped_chars": packed.trace.dropped_character_budget,
                     "dropped_tokens": packed.trace.dropped_token_budget,
                     "estimated_tokens": packed.trace.token_estimate}
        return packed.bundle


async def replay(db, query, record, ranking):
    if MAX_CHARS != MAX_SOURCE_WINDOW_CHARS:
        raise ValueError("diagnostic length limit has drifted")
    question = query["question"]
    scope = MemoryScope("development", session_id=query["case_id"])
    originals = {}
    for session in record["sessions"]:
        time = datetime.fromisoformat(session["occurred_at"])
        for i, turn in enumerate(session["turns"]):
            key = f"{session['source_id']}.t{i:04d}"
            originals[key] = (turn["role"] + ": " + turn["content"], time)
    repo = SQLiteMemoryRepository(db)
    await repo.initialize()
    candidates = []
    async with repo.unit_of_work() as uow:
        for rank, (key, size) in enumerate(ranking, 1):
            content, time = originals[key]
            if len(content) != size:
                raise ValueError("source length drift")
            if size > MAX_CHARS:
                continue
            await uow.append_event(MemoryEvent(scope, "agent.memory", content, id=key,
                                               occurred_at=time, ingested_at=time))
            item = MemoryItem(key, MemoryKind.EVENT, content, 1 / rank, time,
                              {"source_event_ids": (key,)})
            candidates.append(FusedCandidate(item, item.score, (key,), (("lexical", rank),), ("bm25",)))
    pipeline = AuditPool(scope, question, candidates)
    arms = {}
    async with AgentMemory.local(db, scope=scope, recall_pipeline=pipeline,
                                 limits=MemoryLimits(max_recall_items=64,
                                                     max_context_tokens=64 * MAX_CHARS)) as memory:
        for arm in ARMS:
            pipeline.arm = arm
            depth = 8 if arm == "default8" else int(arm.removeprefix("candidate"))
            bundle = await memory.recall(question, limit=depth,
                                         token_budget=1200 if arm == "default8" else depth * MAX_CHARS)
            require_validated_delivery(bundle)
            if any(row.text != originals[row.id][0] for row in bundle.relevant_memories):
                raise ValueError("native source body changed")
            guarded = [row.id for row in bundle.relevant_memories]
            arms[arm] = {**pipeline.last, "guarded": guarded}
    return {"case_id": query["case_id"], "ranking": ranking, "arms": arms}


async def run(prepared):
    frozen = freeze(prepared)
    selected = {row["case_id"] for row in frozen["rows"]}
    queries = _read_selected(prepared / "queries.jsonl", selected)
    records = _read_selected(prepared / "corpus.jsonl", selected)
    with tempfile.TemporaryDirectory() as root:
        rows = [await replay(Path(root) / f"{row['case_id']}.db", queries[row["case_id"]],
                             records[row["case_id"]], row["ranking"])
                for row in frozen["rows"]]
    return {"schema": SCHEMA, "dataset_sha256": DATASET_SHA256, "rows": rows}


def stage_counts(ranking, arm, trace, required):
    depth = 8 if arm == "default8" else int(arm.removeprefix("candidate"))
    prefix = [key for key, _ in ranking[:depth]]
    eligible = [key for key, size in ranking[:depth] if size <= MAX_CHARS]
    if trace["committed"] != eligible:
        raise ValueError("committed candidate drift")
    stages = [prefix, trace["committed"], trace["packed"], trace["guarded"]]
    for left, right in zip(stages, stages[1:]):
        if len(set(right)) != len(right) or not set(right) <= set(left):
            raise ValueError("non-subset candidate transition")
    if (sum(trace[k] for k in ("dropped_items", "dropped_chars", "dropped_tokens"))
            != len(eligible) - len(trace["packed"])):
        raise ValueError("packing drop trace mismatch")
    if arm != "default8" and trace["packed"] != eligible:
        raise ValueError("expanded candidate cap did not preserve committed occurrences")
    counts = dict(zip(("ranked", "committed", "packed", "guarded"),
                      (len(required.intersection(stage)) for stage in stages), strict=True))
    n = len(required)
    return {**counts, "required": n,
            "length_loss": counts["ranked"] - counts["committed"],
            "packing_loss": counts["committed"] - counts["packed"],
            "guard_loss": counts["packed"] - counts["guarded"],
            "complete": int(bool(required) and counts["guarded"] == n),
            "estimated_tokens": trace["estimated_tokens"]}


def score(prepared, frozen, expected_sha, data):
    if sha(frozen) != expected_sha:
        raise ValueError("unexpected frozen native trace")
    artifact = json.loads(frozen.read_text(encoding="utf-8"))
    expected = freeze(prepared)
    if (artifact["schema"] != SCHEMA or artifact["dataset_sha256"] != DATASET_SHA256
            or [{"case_id": row["case_id"], "ranking": row["ranking"]}
                for row in artifact["rows"]] != expected["rows"]):
        raise ValueError("native trace differs from frozen ranking")
    if sha(data) != DATASET_SHA256:
        raise ValueError("unexpected evaluator dataset")
    by_case = {row["case_id"]: row for row in artifact["rows"]}
    cases, unscored = [], []
    for raw in json.loads(data.read_text(encoding="utf-8")):
        key = "case-" + stable(raw["question_id"])[:24]
        if key not in by_case:
            continue
        row = by_case.pop(key)
        required, unusable = labelled_turn_ids(raw)
        if set(row["arms"]) != set(ARMS):
            raise ValueError("unexpected native replay arms")
        for arm in ARMS:
            stage_counts(row["ranking"], arm, row["arms"][arm], set())
        if "_abs" in raw["question_id"] or unusable or not required:
            unscored.append(key)
            continue
        cases.append({"case_id": key, "arms": {
            arm: stage_counts(row["ranking"], arm, row["arms"][arm], required) for arm in ARMS}})
    if by_case or len(cases) + len(unscored) != 50:
        raise ValueError("incomplete development cohort")
    summary = {arm: {k: sum(row["arms"][arm][k] for row in cases)
                     for k in cases[0]["arms"][arm]} for arm in ARMS}
    return {"schema": SCHEMA, "frozen_sha256": expected_sha, "scored": len(cases),
            "unscored": len(unscored), "summary": summary, "cases": cases,
            "qa_accuracy": None, "model_calls": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("run", "score"))
    for name in ("prepared", "output", "frozen", "data"):
        parser.add_argument("--" + name, type=Path, required=name in ("prepared", "output"))
    parser.add_argument("--frozen-sha256")
    args = parser.parse_args()
    result = (asyncio.run(run(args.prepared)) if args.command == "run" else
              score(args.prepared, args.frozen, args.frozen_sha256, args.data))
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    print(sha(args.output))


if __name__ == "__main__":
    main()
