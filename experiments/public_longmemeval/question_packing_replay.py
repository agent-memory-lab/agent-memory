"""Blind selection on frozen LongMemEval candidates, followed by separate evidence scoring."""

import argparse
import hashlib
import json
import random
import re
import statistics
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path
from time import perf_counter

from agent_memory.domain import MemoryItem, MemoryKind, MemoryQuery, MemoryScope
from agent_memory.retrieval.coverage_plan import question_time_reference
from agent_memory.retrieval.evidence_research_contracts import EvidenceRequirement, QueryContract
from agent_memory.retrieval.lossless_packing import LosslessBudget
from agent_memory.retrieval.question_packing import QuestionPacking, pack_for_question

# A host with explicit requirements uses QueryContract directly. This offline host
# has only blind question text, and declares multiple needs only on explicit cues.
COMPARISON = re.compile(
    r"\b(compare|comparison|differences?|similarities|versus|both)\b|\bbetween\b.+\band\b", re.I
)
COLLECTION = re.compile(r"\b(list all|all (?:the|of)|how many|every (?:time|project))\b", re.I)


def plan_for(query):
    if COLLECTION.search(query.text):
        reqs = (
            EvidenceRequirement("set", query.text, "enumeration", ("native", "census"), "sessions"),
        )
    elif COMPARISON.search(query.text):
        reqs = tuple(EvidenceRequirement(key, query.text) for key in ("first", "second"))
    else:
        reqs = (EvidenceRequirement("fact", query.text),)
    return QuestionPacking.for_contract(QueryContract(query, reqs))


def render(question, items):
    return json.dumps(
        {
            "instruction": "Answer from the cited records. Abstain if evidence is insufficient.",
            "question": question,
            **question_time_reference(question),
            "evidence": [
                {
                    "id": i.id,
                    "source": i.metadata["source_event_ids"],
                    "span": i.metadata.get("source_span"),
                    "date": i.occurred_at.isoformat(),
                    "text": i.text,
                }
                for i in items
            ],
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def intervals(items, geometry, candidates):
    result = {}
    for item in items:
        start, end = (item.metadata["source_span"][key] for key in ("start", "end"))
        assert any(
            c.id == item.id
            and c.metadata["source_revision"] == item.metadata["source_revision"]
            and c.metadata["source_span"]["start"]
            <= start
            <= end
            <= c.metadata["source_span"]["end"]
            and c.text[
                start - c.metadata["source_span"]["start"] : end
                - c.metadata["source_span"]["start"]
            ]
            == item.text
            for c in candidates
        )
        offset = geometry[item.id]["session_char_start"]
        result.setdefault(geometry[item.id]["source_id"], []).append([start + offset, end + offset])
    return result


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def freeze_case(task):
    import tiktoken

    stage, cid, expected_hash = task
    enc = tiktoken.get_encoding("cl100k_base")
    path = stage / "cases" / (cid + ".json")
    assert sha(path) == expected_hash
    data = read(path)
    captured = data["arms"]["agent-memory-v2"]["packing_input"]
    assert not captured["state"]
    q = MemoryQuery(
        MemoryScope("offline", session_id=cid),
        data["question"],
        limit=8,
        token_budget=2048,
        include_current_state=False,
        trace_enabled=False,
    )
    items = tuple(
        MemoryItem(
            v["id"],
            MemoryKind(v["kind"]),
            v["text"],
            v["score"],
            datetime.fromisoformat(v["occurred_at"]),
            v["metadata"],
        )
        for v in captured["candidates"]
    )
    budget = LosslessBudget(
        lambda _, evidence: len(enc.encode_ordinary(render(q.text, evidence))), enc.name
    )
    planned = plan_for(q)
    geometry = data["source_event_geometry"]
    arms = {}
    for name, plan in (("v2", QuestionPacking("fact", "v2")), ("question", planned)):
        start = perf_counter()
        packed = pack_for_question(q, (), items, plan, budget)
        assert packed.tokens == budget.measure((), packed.items) <= q.token_budget
        arms[name] = {
            "ms": (perf_counter() - start) * 1000,
            "tokens": packed.tokens,
            "spans": intervals(packed.items, geometry, items),
        }
    return {
        "id": cid,
        "plan": planned.kind,
        "arms": arms,
        "candidate_spans": intervals(items, geometry, items),
    }


def freeze(stage, prepared, output, workers):
    import tiktoken

    enc = tiktoken.get_encoding("cl100k_base")
    split = prepared / "holdout.case-ids.json"
    ids = read(split)
    frozen = read(stage / "frozen.json")
    output.mkdir(parents=True, exist_ok=False)
    (output / "protocol.json").write_text(
        json.dumps(
            {
                "cohort_sha256": sha(split),
                "stage_manifest_sha256": sha(stage / "frozen.json"),
                "runner_sha256": sha(Path(__file__)),
                "use_gold_during_selection": False,
                "cases": len(ids),
                "items": 8,
                "full_reader_budget": 2048,
                "tokenizer": enc.name,
                "units": "tokens of entire serialized reader input",
                "arms": ["fixed v2", "host question policy"],
                "frozen_original_retrieval_arm": "agent-memory-v2",
            },
            indent=2,
        )
    )
    with (output / "deliveries.jsonl").open("x") as sink:
        tasks = [(stage, cid, frozen["case_sha256"][cid]) for cid in ids]
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for result in pool.map(freeze_case, tasks):
                print(json.dumps(result), file=sink)
    (output / "frozen.json").write_text(
        json.dumps(
            {
                "deliveries_sha256": sha(output / "deliveries.jsonl"),
                "protocol_sha256": sha(output / "protocol.json"),
            }
        )
    )


def covers(spans, start, end):
    cursor = start
    for left, right in sorted(spans):
        if left > cursor:
            break
        cursor = max(cursor, right)
    return cursor >= end


def paired_intervals(rows, *, names=("all_sources", "all_marked_turns")):
    # Shared original answer sources join questions into clusters transitively.
    parent = {}

    def root(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for ids, _ in rows:
        for source in ids[1:]:
            parent[root(source)] = root(ids[0])
    clusters = defaultdict(list)
    for ids, pair in rows:
        clusters[root(ids[0])].append(pair)
    groups = list(clusters.values())
    rng = random.Random(17)
    samples = [[], []]
    for _ in range(2000):
        draw = [p for g in rng.choices(groups, k=len(groups)) for p in g]
        for i in range(2):
            samples[i].append(sum(p[i] for p in draw) / len(draw))
    return {
        "source_clusters": len(groups),
        "resamples": 2000,
        "seed": 17,
        "95pct_paired_rate_difference": {
            k: [sorted(v)[49], sorted(v)[1949]]
            for k, v in zip(names, samples, strict=True)
        },
    }


def score(benchmark, output):
    frozen = read(output / "frozen.json")
    assert sha(output / "deliveries.jsonl") == frozen["deliveries_sha256"]
    assert sha(output / "protocol.json") == frozen["protocol_sha256"]
    gold = {
        row["case_id"]: row
        for row in map(
            json.loads, (benchmark / "prepared/gold.evaluator-only.jsonl").read_text().splitlines()
        )
    }
    turns = {
        row["case_id"]: row["turns"]
        for row in read(benchmark / "answer-turn-cases.json")
        if row["arm"] == "agent-memory-v2"
    }
    deliveries = list(map(json.loads, (output / "deliveries.jsonl").read_text().splitlines()))
    metrics, per_case = {}, {}
    for arm in ("candidates", "v2", "question"):
        all_sources = all_turns = any_source = 0
        times, tokens = [], []
        for case in deliveries:
            target = gold[case["id"]]
            if arm == "candidates":
                spans = case["candidate_spans"]
            else:
                value = case["arms"][arm]
                spans = value["spans"]
                times.append(value["ms"])
                tokens.append(value["tokens"])
            if not target["abstention"]:
                required = set(target["answer_source_ids"])
                labels = turns[case["id"]]
                assert required and labels
                all_sources += required.issubset(spans)
                any_source += bool(required.intersection(spans))
                per_case[(case["id"], arm)] = (
                    int(required.issubset(spans)),
                    int(
                        all(
                            covers(spans.get(t["source_id"], []), t["body_start"], t["body_end"])
                            for t in labels
                        )
                    ),
                )
                all_turns += all(
                    covers(spans.get(t["source_id"], []), t["body_start"], t["body_end"])
                    for t in labels
                )
        stats = {
            "all_sources": all_sources,
            "any_source": any_source,
            "all_marked_turns": all_turns,
        }
        if times:
            stats.update(
                p50_packing_ms=statistics.median(times),
                p95_packing_ms=sorted(times)[int(0.95 * (len(times) - 1))],
                max_reader_tokens=max(tokens),
                mean_reader_tokens=statistics.mean(tokens),
            )
        metrics[arm] = stats
    answerable = sum(not gold[d["id"]]["abstention"] for d in deliveries)
    pairs = []
    for case in deliveries:
        target = gold[case["id"]]
        if target["abstention"]:
            continue
        required = set(target["answer_source_ids"])
        sources = sorted(
            key for key, ids in target["original_source_map"].items() if required.intersection(ids)
        )
        assert sources
        diff = tuple(
            x - y
            for x, y in zip(
                per_case[(case["id"], "question")], per_case[(case["id"], "v2")], strict=True
            )
        )
        pairs.append((sources, diff))
    (output / "scores.json").write_text(
        json.dumps(
            {
                "cases": len(deliveries),
                "answerable": answerable,
                "abstention_cases": len(deliveries) - answerable,
                "question_modes": Counter(d["plan"] for d in deliveries),
                "metrics": metrics,
                "paired": paired_intervals(pairs),
                "new_model_calls": 0,
                "measures": "source and turn coverage on historical holdout",
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("freeze", "score"))
    parser.add_argument("--stage", type=Path)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--benchmark", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    a = parser.parse_args()
    if a.mode == "freeze":
        freeze(a.stage, a.benchmark / "prepared", a.output, a.workers)
    else:
        score(a.benchmark, a.output)
