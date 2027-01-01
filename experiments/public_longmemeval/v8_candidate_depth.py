"""Gold-blind single-turn candidate depth audit; no model or QA claims."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .public_retrieval import BlindSession, DATASET_SHA256, blind_sessions, bm25, sha, stable
from .v8_preflight import PROTOCOL_DIR, verify_protocol

DEPTHS = (8, 16, 32, 64)
# Match PR #71's complete-event admission policy for this diagnostic only.
MAX_CHARS = 4096
SCHEMA = "v8-turn-depth/1"


def ranked_turns(question, record):
    blind_sessions(record)
    turns = []
    for session in record["sessions"]:
        for i, turn in enumerate(session["turns"]):
            key = f"{session['source_id']}.t{i:04d}"
            turns.append(BlindSession(key, session["occurred_at"],
                                      turn["role"] + ": " + turn["content"]))
    lengths = {row.source_id: len(row.text) for row in turns}
    if len(lengths) != len(turns):
        raise ValueError("duplicate turn occurrence")
    rank = bm25(question, turns, DEPTHS[-1])
    return [[key, lengths[key]] for key in rank]


def pools(ranking, depth):
    """Keep rank-prefix semantics separate from a bounded eligible refill."""
    if depth not in DEPTHS:
        raise ValueError("unsupported depth")
    prefix = ranking[:depth]
    eligible = [key for key, size in ranking if size <= MAX_CHARS]
    return {
        "ranked": [key for key, _ in prefix],
        "strict": [key for key, size in prefix if size <= MAX_CHARS],
        "refill": eligible[:depth],
    }


def _read_selected(path, selected):
    rows = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            key = row["case_id"]
            if key in selected:
                if key in rows:
                    raise ValueError("duplicate development case")
                rows[key] = row
    if set(rows) != selected:
        raise ValueError("incomplete development cohort")
    return rows


def freeze(prepared):
    pins = verify_protocol(PROTOCOL_DIR)["artifacts"]
    names = ("development.case-ids.json", "queries.jsonl", "corpus.jsonl")
    for name in names:
        if sha(prepared / name) != pins[name]:
            raise ValueError("unexpected frozen input: " + name)
    selected = set(json.loads((prepared / names[0]).read_text(encoding="utf-8")))
    if len(selected) != 50:
        raise ValueError("expected frozen development cohort")
    queries = _read_selected(prepared / names[1], selected)
    corpus = _read_selected(prepared / names[2], selected)
    rows = []
    for key in sorted(selected):
        query = queries.pop(key)
        if set(query) != {"case_id", "question", "question_date"}:
            raise ValueError("unexpected query metadata")
        rows.append({"case_id": key, "ranking": ranked_turns(query["question"], corpus.pop(key))})
    return {"schema": SCHEMA, "dataset_sha256": DATASET_SHA256,
            "inputs": {name: pins[name] for name in names},
            "depths": list(DEPTHS), "max_chars": MAX_CHARS,
            "rows": rows}


def labelled_turn_ids(raw):
    required, unusable = set(), 0
    for index, turns in enumerate(raw["haystack_sessions"]):
        kept = 0
        for turn in turns:
            marked = turn.get("has_answer") is True
            if turn["role"] not in {"user", "assistant"}:
                unusable += int(marked)
                continue
            if marked:
                if turn["content"].strip():
                    required.add(f"session-{index:04d}.t{kept:04d}")
                else:
                    unusable += 1
            kept += 1
    return required, unusable


def score_case(ranking, required, depth):
    if not required:
        raise ValueError("required labels must be nonempty")
    selected = pools(ranking, depth)
    counts = {name: len(required.intersection(ids)) for name, ids in selected.items()}
    n = len(required)
    return {"required": n, **counts,
            "rank_missing": n - counts["ranked"],
            "strict_length_missing": counts["ranked"] - counts["strict"],
            "refill_recovered": counts["refill"] - counts["strict"],
            "strict_candidate_count": len(selected["strict"]),
            "refill_candidate_count": len(selected["refill"]),
            "refill_max_rank": max((i for i, (key, _) in enumerate(ranking, 1)
                                    if key in selected["refill"]), default=0)}


def summarize(rows):
    fields = ("required", "ranked", "strict", "refill", "rank_missing",
              "strict_length_missing", "refill_recovered")
    result = {}
    for depth in DEPTHS:
        values = [row["depths"][str(depth)] for row in rows]
        totals = {key: sum(row[key] for row in values) for key in fields}
        result[str(depth)] = {
            **totals,
            "questions": len(values),
            **{name + "_complete": sum(row[name] == row["required"] for row in values)
               for name in ("ranked", "strict", "refill")},
            "refill_max_rank": max((row["refill_max_rank"] for row in values), default=0),
        }
    return result


def score(prepared, frozen, data, expected_sha):
    if sha(frozen) != expected_sha:
        raise ValueError("frozen ranking digest mismatch")
    artifact = json.loads(frozen.read_text(encoding="utf-8"))
    # Reproduce from blind inputs before opening or parsing evaluator labels.
    if artifact != freeze(prepared):
        raise ValueError("frozen ranking differs from blind replay")
    if sha(data) != DATASET_SHA256:
        raise ValueError("unexpected evaluator dataset")
    rankings = {row["case_id"]: row["ranking"] for row in artifact["rows"]}
    rows, unscored = [], []
    for raw in json.loads(data.read_text(encoding="utf-8")):
        qid = raw["question_id"]
        key = "case-" + stable(qid)[:24]
        if key not in rankings:
            continue
        ranking = rankings.pop(key)
        required, unusable = labelled_turn_ids(raw)
        if "_abs" in qid or unusable or not required:
            unscored.append({"case_id": key, "reason": "abstention" if "_abs" in qid else
                             "unusable_or_missing_labels"})
            continue
        rows.append({"case_id": key, "question_type": raw["question_type"],
                     "depths": {str(d): score_case(ranking, required, d) for d in DEPTHS}})
    if rankings or len(rows) + len(unscored) != 50:
        raise ValueError("incomplete evaluator cohort")
    return {"schema": SCHEMA, "frozen_sha256": expected_sha, "scored": len(rows),
            "unscored": sorted(unscored, key=lambda r: r["case_id"]),
            "summary": summarize(rows), "cases": sorted(rows, key=lambda r: r["case_id"]),
            "qa_accuracy": None, "model_calls": 0,
            "scope": "offline BM25 ranking and hypothetical size admission, not native recall"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("freeze", "score"):
        p = sub.add_parser(name)
        p.add_argument("--prepared", type=Path, required=True)
        p.add_argument("--output", type=Path, required=True)
        if name == "score":
            p.add_argument("--frozen", type=Path, required=True)
            p.add_argument("--frozen-sha256", required=True)
            p.add_argument("--data", type=Path, required=True)
    args = parser.parse_args()
    result = (freeze(args.prepared) if args.command == "freeze" else
              score(args.prepared, args.frozen, args.data, args.frozen_sha256))
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    print(sha(args.output))


if __name__ == "__main__":
    main()
