"""Score a verified blind development replay using a separately pinned projection.

The custodian must preserve original answer-source clustering with opaque IDs.
No raw dataset, original question IDs, answer text or held-out labels are needed.
This is an evaluator entry point, not a process sandbox or provenance authority.
"""
import argparse
from hashlib import sha256
from pathlib import Path
import math
import re

from . import v8_blind_projection as projection
from . import v8_projected_selection as projected
from . import v8_window_oracle as oracle


FIELDS = {"case_id", "question_type", "abstention", "unusable", "turns",
          "answer_source_ids", "source_clusters"}


def turn_ranges(record):
    """Exact nonempty content ranges in the blind transcript serialization."""
    ranges = {}
    for session in record["sessions"]:
        offset, valid = 0, set()
        for turn in session["turns"]:
            start = offset + len(turn["role"]) + 2
            end = start + len(turn["content"])
            if turn["content"].strip():
                valid.add((start, end))
            offset = end + 1
        ranges[session["source_id"]] = valid
    return ranges


def _unique_strings(values, allowed=None, pattern=None):
    if (not isinstance(values, list)
            or any(not isinstance(v, str) or (allowed is not None and v not in allowed)
                   or (pattern is not None and not re.fullmatch(pattern, v)) for v in values)
            or len(set(values)) != len(values)):
        raise ValueError("invalid scoring identities")


def load_scoring_projection(path, *, scoring_sha256, blind_sha256, manifest, records):
    """Validate only development labels and their exact blind source coordinates."""
    packet = projection._json(projection._read(path, scoring_sha256))
    expected = dict(schema="v8-development-scoring/1",
                    dataset_sha256=projection.DATASET_SHA256,
                    development_ids_sha256=projection.DEVELOPMENT_IDS_SHA256,
                    blind_manifest_sha256=blind_sha256,
                    prepared_manifest_sha256=manifest["prepared_manifest_sha256"])
    if (not isinstance(packet, dict) or set(packet) != {*expected, "rows"}
            or any(packet[k] != v for k, v in expected.items())
            or not isinstance(packet["rows"], list)):
        raise ValueError("scoring lineage mismatch")
    gold, labels, clusters = {}, {}, {}
    for row in packet["rows"]:
        if not isinstance(row, dict) or set(row) != FIELDS:
            raise ValueError("unexpected scoring metadata")
        cid = row["case_id"]
        if not isinstance(cid, str) or cid not in records or cid in gold:
            raise ValueError("foreign or duplicate scoring case")
        if (type(row["abstention"]) is not bool or type(row["unusable"]) is not int
                or row["unusable"] < 0 or not isinstance(row["question_type"], str)
                or not row["question_type"] or not isinstance(row["turns"], dict)):
            raise ValueError("invalid scoring labels")
        ranges = turn_ranges(records[cid])
        _unique_strings(row["answer_source_ids"], allowed=ranges)
        _unique_strings(row["source_clusters"], pattern=r"cluster-[0-9a-f]{64}")
        for sid, spans in row["turns"].items():
            if sid not in ranges or not isinstance(spans, list) or not spans:
                raise ValueError("invalid labelled source")
            seen = set()
            for span in spans:
                if (not isinstance(span, list) or len(span) != 2
                        or any(type(v) is not int for v in span)
                        or tuple(span) not in ranges[sid] or tuple(span) in seen):
                    raise ValueError("not an exact labelled turn")
                seen.add(tuple(span))
        if not row["abstention"] and not row["unusable"] and row["turns"]:
            if (not row["answer_source_ids"] or not row["source_clusters"]
                    or sum(map(len, row["turns"].values())) > 5):
                raise ValueError("invalid scored case")
        labels[cid] = (row["turns"], row["unusable"])
        clusters[cid] = sorted(row["source_clusters"])
        gold[cid] = {k: row[k] for k in ("question_type", "abstention", "answer_source_ids")}
    if gold.keys() != records.keys():
        raise ValueError("incomplete scoring cohort")
    return gold, labels, clusters


def audit_projected(root, candidates, matched, selections, scoring, *, manifest_sha256,
                    scoring_sha256, complete_turn_groups=False):
    """Reproduce the freeze before opening evaluator data; share the legacy metric core."""
    raw = selections.read_bytes()
    frozen = projection._json(raw)
    replay, traced, paired = projected.freeze_projected(
        root, candidates, matched, manifest_sha256=manifest_sha256,
        complete_turn_groups=complete_turn_groups)
    oracle.verify_frozen(frozen, replay)
    manifest, _, records = projection.load_blind_projection(root, manifest_sha256=manifest_sha256)
    gold, labels, clusters = load_scoring_projection(
        scoring, scoring_sha256=scoring_sha256, blind_sha256=manifest_sha256,
        manifest=manifest, records=records)
    result = oracle.score_cases(frozen, traced, paired, records, labels, gold, clusters)
    return dict(schema="v8-projected-development-oracle/1", split="development",
                **{k: v for k, v in frozen.items() if k not in ("rows", "schema")},
                scoring_projection_sha256=scoring_sha256, dataset_sha256=projection.DATASET_SHA256,
                selections_sha256=sha256(raw).hexdigest(),
                evaluator_sha256=oracle.sha(Path(__file__)),
                metrics_core_sha256=oracle.sha(Path(oracle.__file__)), **result)



# Rounded public development summary from phase-02-window-replay.md at revision 9.
# Evaluator-only: never use these values to select or tune an arm.
HISTORICAL_SUMMARY = {
    "native": (58, 31, 79.92, 92.65, 2036.7),
    "bm25": (58, 31, 81.06, 94.92, 2038.0),
    "rank": (60, 31, 80.83, 91.52, 2009.8),
    "turn": (64, 35, 85.00, 93.79, 2013.8),
    "user_turn": (63, 35, 85.23, 91.89, 2012.8),
    "guarded": (62, 32, 83.11, 91.52, 2011.5),
    "excerpts": (63, 33, 82.73, 93.79, 2013.5),
}


def verify_historical_summary(report):
    """Check published controls, not per-case identity or statistical superiority."""
    def require(value, expected, field):
        if type(value) is not type(expected) or value != expected:
            raise ValueError("historical summary mismatch: " + field)

    def rounded(value, expected, scale, digits, field):
        if (type(value) not in (int, float) or not math.isfinite(value)
                or abs(value * scale - expected) > 0.5 * 10 ** -digits + 1e-10):
            raise ValueError("historical summary mismatch: " + field)

    require(report["cases"], 44, "cases")
    require(report["labelled_turns"], 79, "labelled_turns")
    require(report["excluded"], {"abstention": 6}, "excluded")
    for arm, expected in HISTORICAL_SUMMARY.items():
        row = report["metrics"][arm]
        full, all_full, macro, recall, tokens = expected
        require(row["turns"], full, arm + ".turns")
        require(row["all_full_cases"], all_full, arm + ".all_full_cases")
        rounded(row["case_macro"], macro, 100, 2, arm + ".case_macro")
        rounded(row["session_recall"], recall, 100, 2, arm + ".session_recall")
        rounded(row["mean_estimated_tokens"], tokens, 1, 1, arm + ".mean_estimated_tokens")
    for key in ("candidate_full", "whole_window_max"):
        require(report["metrics"][key]["turns"], 78, key + ".turns")
        require(report["metrics"][key]["all_full_cases"], 43, key + ".all_full_cases")
    paired = report["metrics"]["turn"]["vs_bm25"]
    for key, expected in (("source_clusters", 44), ("improved", 7), ("regressed", 2)):
        require(paired[key], expected, "turn.vs_bm25." + key)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("projection", "candidates", "matched", "selections", "scoring", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--scoring-sha256", required=True)
    parser.add_argument("--complete-turn-groups", action="store_true")
    parser.add_argument("--require-historical-summary", action="store_true",
                        help="Check published historical controls before writing the report")
    args = parser.parse_args()
    report = audit_projected(args.projection, args.candidates, args.matched, args.selections,
                             args.scoring, manifest_sha256=args.manifest_sha256,
                             scoring_sha256=args.scoring_sha256,
                             complete_turn_groups=args.complete_turn_groups)
    if args.require_historical_summary:
        verify_historical_summary(report)
        report["historical_summary_verified"] = True
    else:
        report["historical_summary_verified"] = False
    oracle.dev.write_new(args.output, report)


if __name__ == "__main__":
    main()
