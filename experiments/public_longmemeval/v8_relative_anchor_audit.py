"""Development-only conditional relative-date hypotheses.

Session timestamps are reference candidates, NOT verified event dates. Even an
exact lexical offset is insufficient without speaker, anchor and event binding.
Never construct DateWitness or deliver an answer from these hypotheses.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta
import json
from pathlib import Path
import re

from . import v8_temporal_operand_inventory as previous
from . import v8_candidate_depth as depth
from .public_retrieval import DATASET_SHA256, blind_sessions, sha, stable

SCHEMA = "v8-relative-anchor-audit/1"
NUMBERS = dict(zip("one two three four five six seven eight nine ten".split(), range(1, 11)))
NUMBERS.update(a=1, an=1)
EXPRESSION = re.compile(
    r"\b(?:the day before yesterday|day before yesterday|the day after tomorrow|"
    r"day after tomorrow|yesterday|tomorrow|today)\b"
    r"|(?<![\w.])(?:\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten|a|an)"
    r"\s+(?:days?|weeks?)\s+ago\b", re.I)
COMPOUND_PREFIX = re.compile(
    r"(?:\b(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|"
    r"thousand|point|minus|negative|about|around|approximately|almost|nearly|"
    r"over|under|some|roughly|and)\s*[- ]?|\d[.,-])\s*$", re.I)


def relative_hypotheses(text, anchor):
    """Return original spans and conditional days; no event semantics inferred."""
    stamp = datetime.fromisoformat(anchor)
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("explicit anchor offset required")
    base = stamp.date()  # dataset calendar representation; never silently convert zones
    result = []
    for m in EXPRESSION.finditer(text):
        phrase = m.group().casefold()
        prefix = text[max(0, m.start()-48):m.start()]
        if phrase.endswith(" ago"):
            if COMPOUND_PREFIX.search(prefix):
                continue
            n, unit, _ = phrase.split()
            count = int(n) if n.isdecimal() else NUMBERS[n]
            if not 1 <= count <= 366:
                continue
            delta = -count * (7 if unit.startswith("week") else 1)
        elif phrase.endswith("before yesterday"):
            delta = -2
        elif phrase.endswith("after tomorrow"):
            delta = 2
        else:
            delta = {"yesterday": -1, "today": 0, "tomorrow": 1}[phrase]
        try:
            day = (base + timedelta(days=delta)).isoformat()
        except OverflowError:
            continue
        result.append((m.start(), m.end(), day))
    return result


def freeze(prepared):
    ranking = depth.freeze(prepared)
    selected = {row["case_id"] for row in ranking["rows"]}
    corpus = depth._read_selected(prepared / "corpus.jsonl", selected)
    rows = []
    for row in ranking["rows"]:
        rec = corpus.pop(row["case_id"])
        blind_sessions(rec)
        inventory = {}
        for session in rec["sessions"]:
            anchor = session["occurred_at"]
            for i, turn in enumerate(session["turns"]):
                key = f"{session['source_id']}.t{i:04d}"
                if key in inventory:
                    raise ValueError("duplicate turn")
                content = turn["content"]
                syntax = previous.features(content)
                hypotheses = relative_hypotheses(content, anchor)
                inventory[key] = dict(
                    relative=bool(syntax["relative_mentions"]),
                    days=sorted({h[2] for h in hypotheses}),
                    absolute=syntax["absolute"],
                    spans=len(hypotheses))
        rows.append(dict(case_id=row["case_id"], ranking=row["ranking"], inventory=inventory))
    return dict(schema=SCHEMA, pins=ranking["inputs"], rows=rows)


def summarize(keys, inventory):
    if len(set(keys)) != len(keys) or not set(keys) <= inventory.keys():
        raise ValueError("invalid turn set")
    items = [inventory[k] for k in keys]
    conditional = {d for x in items for d in x["days"]}
    all_days = conditional | {d for x in items for d in x["absolute"]}
    return dict(
        relative_turns=sum(x["relative"] for x in items),
        conditional_turns=sum(bool(x["days"]) for x in items),
        conditional_spans=sum(x["spans"] for x in items),
        distinct_conditional_days=len(conditional),
        distinct_all_days=len(all_days),
        # An unordered day-value pair is a lower bound on semantic binding ambiguity.
        distinct_day_pairs=len(all_days)*(len(all_days)-1)//2,
    )


def score(prepared, frozen, expected_sha, data):
    if sha(frozen) != expected_sha:
        raise ValueError("frozen digest mismatch")
    saved = json.loads(frozen.read_text(encoding="utf-8"))
    if saved != freeze(prepared):
        raise ValueError("blind replay mismatch")
    if sha(data) != DATASET_SHA256:
        raise ValueError("dataset drift")
    rows = {r["case_id"]: r for r in saved["rows"]}
    totals = Counter()
    seen = 0
    for raw in json.loads(data.read_text(encoding="utf-8")):
        qid = raw["question_id"]
        key = "case-" + stable(qid)[:24]
        if key not in rows:
            continue
        row = rows.pop(key)
        seen += 1
        if raw["question_type"] != "temporal-reasoning":
            continue
        totals["temporal_questions"] += 1
        if "_abs" in qid:
            totals["abstention_questions"] += 1
            continue
        gold, unusable = depth.labelled_turn_ids(raw)
        if unusable or not gold:
            totals["unscored"] += 1
            continue
        totals["labelled_questions"] += 1
        inv = row["inventory"]
        gold_stats = summarize(sorted(gold), inv)
        for k, v in gold_stats.items():
            totals["gold_"+k] += v
        totals["gold_any_conditional_questions"] += gold_stats["distinct_conditional_days"] >= 1
        totals["gold_two_conditional_questions"] += gold_stats["distinct_conditional_days"] >= 2
        for d in (8, 64):
            keys = depth.pools(row["ranking"], d)["strict"]
            hit = sorted(gold.intersection(keys))
            all_stats = summarize(keys, inv)
            hit_stats = summarize(hit, inv)
            noise = summarize([k for k in keys if k not in gold], inv)
            pre = f"top{d}_"
            for k, v in all_stats.items():
                totals[pre+"all_"+k] += v
            for k, v in hit_stats.items():
                totals[pre+"label_hit_"+k] += v
            totals[pre+"noise_conditional_turns"] += noise["conditional_turns"]
            totals[pre+"label_hits"] += len(hit)
            totals[pre+"complete_labels"] += len(hit) == len(gold)
            totals[pre+"two_candidate_days_questions"] += all_stats["distinct_all_days"] >= 2
            totals[pre+"two_label_days_questions"] += hit_stats["distinct_all_days"] >= 2
            totals[pre+"two_candidate_not_label_questions"] += (
                all_stats["distinct_all_days"] >= 2 and hit_stats["distinct_all_days"] < 2)
    if rows or seen != 50:
        raise ValueError("development cohort drift")
    return dict(schema=SCHEMA, frozen_sha256=expected_sha, dev_questions=seen,
                model_calls=0, qa_accuracy=None, totals=dict(totals),
                scope="conditional session-anchored lexical hypotheses; no verified event binding or QA")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("freeze", "score"))
    for name in ("prepared", "frozen", "data", "output"):
        p.add_argument("--"+name, type=Path)
    p.add_argument("--frozen-sha")
    a = p.parse_args()
    result = (freeze(a.prepared) if a.command == "freeze" else
              score(a.prepared, a.frozen, a.frozen_sha, a.data))
    with a.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, sort_keys=True, allow_nan=False)
        out.write("\n")
    print("RELATIVE_ANCHOR_SEAL", a.command, sha(a.output))


if __name__ == "__main__":
    main()
