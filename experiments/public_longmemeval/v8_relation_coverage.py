"""Independent coverage audit of the exact 2027-01-01 blind relation plans.

No Reader or judge calls, no answer text, no online decision uses labels.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from . import v8_relation_preflight as p
from .public_retrieval import sha, stable
from .v8_active_score import _visible, paired
from .v8_candidate_depth import labelled_turn_ids

# Historical seals emitted by run 53065471094, not by the scorer.
SEALS = {
    256: "bb38e7ecbbd9e90c65d0b7c03a8cf2ab78b1fba57282ce184cb1d56654315cb4",
    512: "3cf2f5294fc1aa3c22e06dfcc6b80e160b35454616359a0b627f7f7ebfb98bb3",
    1024: "986299c1a3985c1309b50260e34c0540f094309b41bfbf148f591c8cb4ad77a4",
}


def read_frozen(path, limit):
    data = path.read_bytes()
    if sha256(data).hexdigest() != SEALS[limit]:
        raise ValueError("historical blind plan seal mismatch")
    report = json.loads(data)
    if (report["schema"] != "v8-relation-preflight/1"
            or report["dataset"] != p.qa.DATASET_SHA256
            or report["revision"] != p.qa.REVISION
            or report["weight_sha"] != p.qa.WEIGHTS
            or report["template_sha"] != p.qa.TEMPLATE
            or report["input_limit"] != limit or report["core_limit"] != limit*3//4
            or report["summary"]["reader_calls"] != 0
            or len(report["rows"]) != 50
            or len({row["case_id"] for row in report["rows"]}) != 50):
        raise ValueError("blind plan contract mismatch")
    return report


def score_case(row, required, visible):
    if not required or not set(row["ranked"]) <= visible:
        raise ValueError("invalid required or visible evidence")
    ranked = set(row["ranked"])
    core = row["core"]
    arms = {}
    if set(row["arms"]) != set(p.ARMS):
        raise ValueError("unexpected arm")
    for name in p.ARMS:
        item = row["arms"][name]
        packet = item["packet"]
        keys = set(packet)
        if (len(keys) != len(packet) or not keys <= ranked
                or (name != "full" and packet[:len(core)] != core)
                or item["status"] != "ready"):
            raise ValueError("invalid frozen packet")
        arms[name] = dict(hit=len(keys & required),
                          complete=int(required <= keys))
    left = set(row["arms"]["lexical"]["packet"])
    right = set(row["arms"]["relation"]["packet"])
    return dict(required=len(required), visible=len(required & visible),
                ranked=len(required & ranked), arms=arms,
                added=len((right-left) & required),
                displaced=len((left-right) & required))


def score(report, truth):
    rows = []
    cohort = {row["case_id"] for row in report["rows"]}
    if set(truth) != cohort:
        raise ValueError("evaluator cohort mismatch")
    abstentions = 0
    for row in report["rows"]:
        raw = truth[row["case_id"]]
        if "_abs" in raw["question_id"]:
            abstentions += 1
            continue
        required, lost = labelled_turn_ids(raw)
        if lost:
            raise ValueError("unusable required occurrence")
        rows.append(score_case(row, required, _visible(raw)))
    if abstentions != 6 or len(rows) != 44 or sum(r["required"] for r in rows) != 79:
        raise ValueError("unexpected frozen label totals")
    return dict(
        input_limit=report["input_limit"], answerable=44, abstentions=6,
        required=sum(r["required"] for r in rows),
        visible=sum(r["visible"] for r in rows),
        ranked=sum(r["ranked"] for r in rows),
        visible_complete=sum(r["visible"] == r["required"] for r in rows),
        ranked_complete=sum(r["ranked"] == r["required"] for r in rows),
        arms={a: dict(hit=sum(r["arms"][a]["hit"] for r in rows),
                      complete=sum(r["arms"][a]["complete"] for r in rows))
              for a in p.ARMS},
        complete_deltas={f"{a}_to_{b}": paired(
            [r["arms"][b]["complete"]-r["arms"][a]["complete"] for r in rows])
            for a,b in (("full","lexical"),("lexical","relation"),("full","relation"))},
        added=sum(r["added"] for r in rows),
        displaced=sum(r["displaced"] for r in rows),
        qa_accuracy=None, reader_calls=0, judge_calls=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plans", type=Path, required=True)
    parser.add_argument("--data", type=Path, required=True)
    args = parser.parse_args()
    # Authenticate ALL historical blind plans before opening the evaluator dataset.
    reports = [read_frozen(args.plans / f"plan-{limit}.json", limit)
               for limit in p.LIMITS]
    cohort = {row["case_id"] for row in reports[0]["rows"]}
    if any({row["case_id"] for row in report["rows"]} != cohort
           for report in reports):
        raise ValueError("cross-budget cohort drift")
    if sha(args.data) != p.qa.DATASET_SHA256:
        raise ValueError("evaluator dataset mismatch")
    truth = {}
    for raw in json.loads(args.data.read_text(encoding="utf-8")):
        key = "case-" + stable(raw["question_id"])[:24]
        if key in cohort:
            if key in truth:
                raise ValueError("duplicate evaluator case")
            truth[key] = raw
    for report in reports:
        print("RELATION_COVERAGE", json.dumps(score(report, truth), sort_keys=True),
              flush=True)


if __name__ == "__main__":
    main()
