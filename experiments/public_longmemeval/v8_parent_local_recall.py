"""Development-only parent-IDF local-span recall; no evidence deletion or QA.

Index exact overlapping source spans before seeing the question. Use parent-level
document frequency (not window frequency), max local BM25, and fixed rank fusion.
Only return original turn IDs; a hit is NOT a sufficient citation. No production
state change, extraction model, label-guided selection, or Reader invocation.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import random
import re

from .public_retrieval import (
    BlindSession, DATASET_SHA256, blind_sessions, bm25, sha, stable, terms,
)
from .v8_candidate_depth import MAX_CHARS, _read_selected, labelled_turn_ids
from .v8_preflight import PROTOCOL_DIR, verify_protocol

SCHEMA = "v8-parent-local-recall/1"
WIDTH, STRIDE, RANK_CAP = 48, 24, 64
DEPTHS = (8, 16)
ARMS = ("whole", "local", "fusion")


def instant(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("unbound time")
    return dt


def visible_turns(query, corpus):
    blind_sessions(corpus)
    if set(query) != {"case_id", "question", "question_date"} or query["case_id"] != corpus["case_id"]:
        raise ValueError("unbound query")
    ids = [s["source_id"] for s in corpus["sessions"]]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate session")
    cutoff = instant(query["question_date"])
    rows = []
    for s in corpus["sessions"]:
        # Public data has only conversation dates, not separate receipt times.
        # Treat these dates as both occurrence and receipt for this diagnostic.
        if instant(s["occurred_at"]) > cutoff:
            continue
        for i, t in enumerate(s["turns"]):
            if t["role"] not in ("user", "assistant"):
                raise ValueError("unbound speaker")
            key = f"{s['source_id']}.t{i:04d}"
            rows.append(BlindSession(key, s["occurred_at"], t["role"] + ": " + t["content"]))
    return rows


def spans(text):
    """Character spans over whitespace words, not model tokens.

    The first/last interval includes boundary whitespace; every character belongs
    to at least one interval, including punctuation and non-ASCII text.
    """
    words = list(re.finditer(r"\S+", text))
    if not words:
        return [(0, len(text))] if text else []
    result = []
    for j in range(0, len(words), STRIDE):
        stop = min(j + WIDTH, len(words))
        start_char = 0 if j == 0 else words[j].start()
        end_char = len(text) if stop == len(words) else words[stop].start()
        result.append((start_char, end_char))
        if stop == len(words):
            break
    return result


def build_index(rows):
    """Question-independent transient index. No fact extraction or truth claims."""
    parents, units, df = {}, {}, Counter()
    for row in rows:
        key, text = row.source_id, row.text
        if key in parents:
            raise ValueError("duplicate turn")
        parent = Counter(terms(text))
        df.update(parent.keys())
        parents[key] = (len(text), hashlib.sha256(text.encode()).hexdigest())
        # Preserve role in local keys without pretending it is a source span.
        role = text.partition(": ")[0]
        if role not in ("user", "assistant"):
            raise ValueError("unbound role")
        entries = []
        for start, end in spans(text):
            source = text[start:end]
            freq = Counter(terms(source if start == 0 else role + ": " + source))
            entries.append((start, end, freq, sum(freq.values()), len(source.encode())))
        units[key] = entries
    return parents, units, df


def local_rank(question, index):
    parents, units, df = index
    query = set(terms(question))
    n = len(parents)
    lengths = [unit[3] for entries in units.values() for unit in entries]
    average = sum(lengths) / len(lengths) if lengths else 0
    idf = {term: math.log(1 + (n - df[term] + .5) / (df[term] + .5))
           for term in query if df[term]}
    ranked = []
    for key, entries in units.items():
        best = (0., 0, 0)
        for start, end, freq, length, _ in entries:
            score = sum(idf[t] * freq[t] * 2.2 /
                        (freq[t] + 1.2 * (.25 + .75 * length / average))
                        for t in sorted(idf.keys() & freq.keys())) if average else 0.
            if score > best[0]:
                best = (score, start, end)
        if best[0] > 0:
            ranked.append((key, *best))
    ranked.sort(key=lambda x: (-x[1], x[0]))
    return [(key, start, end) for key, _, start, end in ranked[:RANK_CAP]]


def fusion(whole, local):
    scores = Counter()
    for ranking in (whole, local):
        if len(set(ranking)) != len(ranking):
            raise ValueError("duplicate parent in route")
        for i, key in enumerate(ranking, 1):
            scores[key] += 1 / (60 + i)
    return sorted(scores, key=lambda key: (-scores[key], key))[:RANK_CAP]


def rank_case(query, corpus):
    rows = visible_turns(query, corpus)
    index = build_index(rows)
    parents, units, _ = index
    whole = bm25(query["question"], rows, RANK_CAP)
    local_refs = local_rank(query["question"], index)
    local = [key for key, _, _ in local_refs]
    for key, start, end in local_refs:
        if not 0 <= start < end <= parents[key][0]:
            raise ValueError("invalid span")
    rankings = {"whole": whole, "local": local, "fusion": fusion(whole, local)}
    # Freeze only neutral occurrence IDs, lengths, and exact span coordinates.
    # No raw text, question, generated answers or labelled corpus in artifacts.
    return {"case_id": query["case_id"], "rankings": rankings,
            "source_lengths": {key: parents[key][0] for key in set().union(*rankings.values())},
            "local_refs": [[key, parents[key][1], start, end] for key, start, end in local_refs],
            "parent_count": len(rows),
            "unit_count": sum(len(e) for e in units.values()),
            "parent_bytes": sum(len(row.text.encode()) for row in rows),
            "window_bytes": sum(u[4] for e in units.values() for u in e)}


def freeze(prepared):
    pins = verify_protocol(PROTOCOL_DIR)["artifacts"]
    names = ("development.case-ids.json", "queries.jsonl", "corpus.jsonl")
    for name in names:
        if sha(prepared / name) != pins[name]:
            raise ValueError("frozen input drift: " + name)
    selected = set(json.loads((prepared / names[0]).read_text(encoding="utf-8")))
    if len(selected) != 50:
        raise ValueError("cohort drift")
    q = _read_selected(prepared / names[1], selected)
    c = _read_selected(prepared / names[2], selected)
    return {"schema": SCHEMA, "dataset_sha256": DATASET_SHA256,
            "input_pins": {name: pins[name] for name in names},
            "width_words": WIDTH, "stride_words": STRIDE,
            "rows": [rank_case(q[key], c[key]) for key in sorted(selected)]}


def case_counts(row, required, depth):
    arms = {}
    for arm in ARMS:
        top = row["rankings"][arm][:depth]
        admitted = [key for key in top if row["source_lengths"][key] <= MAX_CHARS]
        arms[arm] = {"ranked": len(required.intersection(top)),
                     "admitted": len(required.intersection(admitted)),
                     "candidate_count": len(top), "admitted_count": len(admitted)}
    return arms


def paired_interval(deltas):
    """Exploratory paired question bootstrap, not independent holdout inference."""
    if not deltas:
        raise ValueError("empty paired cohort")
    rng = random.Random(20261222)
    n = len(deltas)
    means = sorted(100 * sum(rng.choices(deltas, k=n)) / n for _ in range(10000))
    return [round(means[249], 3), round(means[9749], 3)]


def score(prepared, frozen, data, expected_sha):
    if sha(frozen) != expected_sha:
        raise ValueError("frozen output drift")
    artifact = json.loads(frozen.read_text(encoding="utf-8"))
    # Reproduce blind output, including coordinates, BEFORE opening labels.
    if artifact != freeze(prepared):
        raise ValueError("blind replay mismatch")
    if sha(data) != DATASET_SHA256:
        raise ValueError("dataset drift")
    indexed = {r["case_id"]: r for r in artifact["rows"]}
    cases, abstentions = [], 0
    for raw in json.loads(data.read_text(encoding="utf-8")):
        qid = raw["question_id"]
        key = "case-" + stable(qid)[:24]
        if key not in indexed:
            continue
        row = indexed.pop(key)
        if "_abs" in qid:
            abstentions += 1
            continue
        required, unusable = labelled_turn_ids(raw)
        if unusable or not required:
            raise ValueError("label cohort drift")
        cases.append({"case_id": key, "required": len(required),
                      "depths": {str(d): case_counts(row, required, d) for d in DEPTHS}})
    if indexed or len(cases) != 44 or abstentions != 6 or sum(x["required"] for x in cases) != 79:
        raise ValueError("evaluation cohort drift")
    summary = {}
    for d in DEPTHS:
        values = [(r["required"], r["depths"][str(d)]) for r in cases]
        entry = {}
        for stage in ("ranked", "admitted"):
            entry[stage] = {}
            base = [int(a["whole"][stage] == n) for n, a in values]
            for arm in ARMS:
                complete = [int(a[arm][stage] == n) for n, a in values]
                delta = [b - a for a, b in zip(base, complete, strict=True)]
                entry[stage][arm] = {
                    "covered_turns": sum(a[arm][stage] for _, a in values),
                    "complete_questions": sum(complete),
                    "gained_questions": delta.count(1), "lost_questions": delta.count(-1),
                    "paired_delta_pp": round(100 * sum(delta) / len(delta), 3),
                    "exploratory_ci95_pp": paired_interval(delta),
                }
        summary[str(d)] = entry
    return {"schema": SCHEMA, "frozen_sha256": expected_sha,
            "scored": len(cases), "abstentions_unscored": abstentions,
            "required_turns": 79, "summary": summary,
            "index_totals": {field: sum(row[field] for row in artifact["rows"])
                             for field in ("parent_count", "unit_count", "parent_bytes", "window_bytes")},
            "cases": sorted(cases, key=lambda r: r["case_id"]),
            "qa_accuracy": None, "model_calls": 0,
            "scope": "causal development retrieval proxy; no semantic facts, Reader, or production authorization"}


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
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, sort_keys=True, indent=2, allow_nan=False)
        out.write("\n")
    print(sha(args.output))


if __name__ == "__main__":
    main()
