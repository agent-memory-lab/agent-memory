"""Reproduce the adaptive handoff ablation on the pinned #71 development run."""
import argparse
from collections import Counter
import json
from pathlib import Path

from .v8_adaptive_handoff import choose_plan
from .v8_cross_run_diagnostic import _load, _rows

TRACE = "6efaa0b776a5b20cb072d4df5d220bb1fb0002170ac9bb71849c7b12100cb47e"
COVERAGE = "fde70244ac47ddd36b4419c354897a0f5c49c4766653c4cde610df2ced1ee6c2"


def replay(directory):
    trace, digest = _load(directory / "trace.json")
    if digest != TRACE:
        raise ValueError("unexpected #71 development trace")
    choices = {}
    for key, row in _rows(trace["rows"]).items():
        plans = row["handoff"]
        _, reason = choose_plan(plans["384"], lambda: plans["512"])
        choices[key] = ("512" if reason == "expanded" else "384", reason)

    scores, score_digest = _load(directory / "coverage.json")
    if score_digest != COVERAGE or scores["trace_sha256"] != digest:
        raise ValueError("unexpected #71 coverage or binding")
    cases = _rows(scores["cases"])
    if cases.keys() != choices.keys():
        raise ValueError("case mismatch")
    totals = {name: Counter() for name in ("384", "512", "adaptive")}
    paired = {name: Counter() for name in ("384", "512")}
    decisions = Counter()
    for row in trace["rows"]:
        key, plans = row["case_id"], row["handoff"]
        limit, reason = choices[key]
        decisions[reason] += 1
        score = cases[key]
        for name, selected in (("384", "384"), ("512", "512"), ("adaptive", limit)):
            plan, metrics = plans[selected], score["handoff_" + selected]
            totals[name].update(packets=int(bool(plan["spans"])),
                                planner_tokens=plan["rendered_tokens"],
                                complete=metrics["all_full"], turns=metrics["full_turns"])
        for name, changes in paired.items():
            a = score["handoff_" + name]
            b = score["handoff_" + limit]
            changes.update(gained=int(b["all_full"] > a["all_full"]),
                           lost=int(b["all_full"] < a["all_full"]),
                           turns_gained=max(b["full_turns"] - a["full_turns"], 0),
                           turns_lost=max(a["full_turns"] - b["full_turns"], 0))
    return dict(trace_sha256=digest, decisions=decisions, totals=totals, adaptive_vs=paired,
                scope="retrospective development handoff replay, planner token counts",
                model_calls=0, answer_accuracy=None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reader-dir", required=True, type=Path)
    print(json.dumps(replay(parser.parse_args().reader_dir), sort_keys=True, indent=2))
