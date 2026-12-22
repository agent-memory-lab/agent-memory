"""Development-only date witness inventory, not semantic extraction or QA.

Freeze all 50 blind cases before opening evaluator labels. Distinguish dates
mentioned in source text from session metadata, which does NOT prove event time.
Do not log source text, dates, question text, or answers. No model calls.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
import json
from pathlib import Path
import re

from . import v8_candidate_depth as depth
from .public_retrieval import DATASET_SHA256, blind_sessions, sha, stable

SCHEMA = "v8-temporal-operand-inventory/1"
MONTHS = ("January February March April May June July August September October November December").split()
MONTH = {k.casefold(): i for i, k in enumerate(MONTHS, 1)}
MONTH.update({k[:3].casefold(): i for i, k in enumerate(MONTHS, 1)})
M = "|".join(sorted(MONTH, key=lambda x: (-len(x), x)))
ISO = re.compile(r"(?<![\w-])(\d{4})-(\d{2})-(\d{2})(?![\w-])")
MDY = re.compile(r"\b("+M+r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,\s*|\s+)(\d{4})\b", re.I)
DMY = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+("+M+r")\.?\s+(\d{4})\b", re.I)
PARTIAL = re.compile(r"\b(?:"+M+r")\.?\s+\d{1,2}(?:st|nd|rd|th)?\b", re.I)
RELATIVE = re.compile(r"\b(?:yesterday|tomorrow|today|(?:last|next|this)\s+(?:week|month|year|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|a|an|several|few)\s+(?:days?|weeks?|months?|years?)\s+(?:ago|later|earlier|before|after))\b", re.I)


def features(text):
    """Literal syntax only; ignore invalid calendar dates, never infer a year."""
    values, spans = set(), []
    for pattern, order in ((ISO, "iso"), (MDY, "mdy"), (DMY, "dmy")):
        for hit in pattern.finditer(text):
            a, b, c = hit.groups()
            try:
                if order == "iso":
                    value = date(int(a), int(b), int(c))
                elif order == "mdy":
                    value = date(int(c), MONTH[a.casefold()], int(b))
                else:
                    value = date(int(c), MONTH[b.casefold()], int(a))
            except ValueError:
                continue
            values.add(value.isoformat())
            spans.append(hit.span())
    partial = sum(not any(a <= m.start() and m.end() <= b for a,b in spans)
                  for m in PARTIAL.finditer(text))
    return {"absolute": sorted(values), "partial_month_day": partial,
            "relative_mentions": len(list(RELATIVE.finditer(text)))}


def pool_summary(keys, by_key):
    if len(set(keys)) != len(keys) or not set(keys) <= set(by_key):
        raise ValueError("invalid turn inventory")
    items = [by_key[k] for k in keys]
    dates = {d for item in items for d in item["absolute"]}
    return dict(turns=len(items),
                absolute_turns=sum(bool(x["absolute"]) for x in items),
                distinct_absolute_dates=len(dates),
                relative_turns=sum(bool(x["relative_mentions"]) for x in items),
                partial_turns=sum(bool(x["partial_month_day"]) for x in items))


def freeze(prepared):
    ranking = depth.freeze(prepared)
    selected = {row["case_id"] for row in ranking["rows"]}
    corpus = depth._read_selected(prepared / "corpus.jsonl", selected)
    queries = depth._read_selected(prepared / "queries.jsonl", selected)
    rows = []
    for row in ranking["rows"]:
        key = row["case_id"]
        rec = corpus.pop(key)
        blind_sessions(rec)
        inventory = {}
        for session in rec["sessions"]:
            for i, turn in enumerate(session["turns"]):
                tid = f"{session['source_id']}.t{i:04d}"
                if tid in inventory:
                    raise ValueError("duplicate turn")
                inventory[tid] = features(turn["content"])
        rows.append(dict(case_id=key, ranking=row["ranking"],
                         query_features=features(queries[key]["question"]),
                         inventory=inventory))
    return dict(schema=SCHEMA, pins=ranking["inputs"], rows=rows)


def score(prepared, frozen, expected_sha, data):
    if sha(frozen) != expected_sha:
        raise ValueError("frozen digest mismatch")
    saved = json.loads(frozen.read_text(encoding="utf-8"))
    if saved != freeze(prepared):
        raise ValueError("blind replay mismatch")
    if sha(data) != DATASET_SHA256:
        raise ValueError("dataset drift")
    rows = {r["case_id"]: r for r in saved["rows"]}
    groups = {}
    seen = 0
    for raw in json.loads(data.read_text(encoding="utf-8")):
        qid = raw["question_id"]
        key = "case-" + stable(qid)[:24]
        if key not in rows:
            continue
        r = rows.pop(key)
        seen += 1
        if raw["question_type"] != "temporal-reasoning":
            continue
        group = "abstention" if "_abs" in qid else "answerable"
        g = groups.setdefault(group, Counter())
        g["questions"] += 1
        inv = r["inventory"]
        gold, unusable = depth.labelled_turn_ids(raw)
        g["query_absolute"] += bool(r["query_features"]["absolute"])
        g["query_relative"] += bool(r["query_features"]["relative_mentions"])
        g["query_partial"] += bool(r["query_features"]["partial_month_day"])
        if group == "abstention" or unusable or not gold:
            g["unscored_labels"] += 1
            continue
        g["labelled_questions"] += 1
        gs = pool_summary(sorted(gold), inv)
        for k, v in gs.items():
            g["gold_" + k] += v
        g["gold_any_absolute_questions"] += gs["distinct_absolute_dates"] >= 1
        g["gold_two_absolute_questions"] += gs["distinct_absolute_dates"] >= 2
        g["gold_relative_questions"] += gs["relative_turns"] >= 1
        for d in (8, 64):
            keys = depth.pools(r["ranking"], d)["strict"]
            all_s = pool_summary(keys, inv)
            hit = sorted(gold.intersection(keys))
            hs = pool_summary(hit, inv)
            pre = f"top{d}_"
            g[pre + "label_hits"] += len(hit)
            g[pre + "complete_labels"] += len(hit) == len(gold)
            g[pre + "any_absolute_questions"] += all_s["distinct_absolute_dates"] >= 1
            g[pre + "two_absolute_questions"] += all_s["distinct_absolute_dates"] >= 2
            g[pre + "gold_two_absolute_questions"] += hs["distinct_absolute_dates"] >= 2
            g[pre + "gold_absolute_turns"] += hs["absolute_turns"]
            g[pre + "gold_relative_turns"] += hs["relative_turns"]
    if rows or seen != 50:
        raise ValueError("development cohort drift")
    return dict(schema=SCHEMA, frozen_sha256=expected_sha, dev_questions=seen,
                model_calls=0, qa_accuracy=None, groups={k:dict(v) for k,v in groups.items()},
                scope="literal syntax only; no event binding, semantic sufficiency, or QA; session timestamps excluded")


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
        json.dump(result, out, ensure_ascii=False, sort_keys=True, allow_nan=False)
        out.write("\n")
    print("TEMPORAL_INVENTORY_SEAL", a.command, sha(a.output))


if __name__ == "__main__":
    main()
