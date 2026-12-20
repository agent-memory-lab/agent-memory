"""Evaluator-only overlap audit. Never emit case IDs, text, hashes of sessions or labels.

No retrieval, QA, scoring, model calls, data split changes or training. Exact overlap
is a risk indicator, not proof of answer leakage: distractor sessions can recur.
"""
from collections import defaultdict
import argparse
import hashlib
import json
from pathlib import Path
import unittest

from .v8_preflight import PROTOCOL_DIR, verify_protocol, _pinned_json
from .public_retrieval import sha


def family(qid):
    return qid.removesuffix("_abs")


def fingerprint(turns):
    # Exclude all source/label metadata; preserve role, text and turn order.
    content = [[t["role"], t["content"]] for t in turns
               if t["role"] in ("user", "assistant")]
    if not content or any(not isinstance(t[1], str) for t in content):
        raise ValueError("invalid session")
    return hashlib.sha256(json.dumps(content, ensure_ascii=False,
                                     separators=(",", ":")).encode()).digest()


def audit(rows, development, holdout):
    dev, held = set(development), set(holdout)
    if (len(dev) != len(development) or len(held) != len(holdout)
            or dev & held or not dev or not held):
        raise ValueError("invalid cohorts")
    seen, sources, contents = set(), {}, {}
    for row in rows:
        qid = row["question_id"]
        if qid in seen or qid not in dev | held:
            raise ValueError("unexpected or repeated case")
        seen.add(qid)
        pairs = list(zip(row["haystack_session_ids"], row["haystack_sessions"], strict=True))
        if not pairs or any(not isinstance(sid, str) or not sid for sid, _ in pairs):
            raise ValueError("invalid source inventory")
        sources[qid] = {sid for sid, _ in pairs}
        contents[qid] = {fingerprint(turns) for _, turns in pairs}
    if seen != dev | held:
        raise ValueError("incomplete case inventory")

    by_family = defaultdict(set)
    for qid in dev:
        by_family[family(qid)].add(qid)
    related = {qid for qid in held if family(qid) in by_family}
    family_pairs = [(d, h) for h in related for d in by_family[family(h)]]
    all_dev_sources = set().union(*(sources[d] for d in dev))
    all_dev_contents = set().union(*(contents[d] for d in dev))
    def summarize(ids, fingerprints):
        return {
            "holdout_cases_with_any_development_overlap": sum(
                bool(ids[h] & fingerprints) for h in held),
            "holdout_cases_with_all_items_in_development": sum(
                ids[h] <= fingerprints for h in held),
            "related_pairs_with_overlap": sum(bool(ids[d] & ids[h]) for d, h in family_pairs),
            "related_pairs_with_identical_sets": sum(ids[d] == ids[h] for d, h in family_pairs),
            "unrelated_holdout_cases_with_any_development_overlap": sum(
                bool(ids[h] & fingerprints) for h in held - related),
        }
    return {
        "schema": "v8-cohort-source-audit/1",
        "development_cases": len(dev), "holdout_cases": len(held),
        "cross_cohort_families": len({family(h) for h in related}),
        "related_holdout_cases": len(related),
        "related_pairs": len(family_pairs),
        "source_id_overlap": summarize(sources, all_dev_sources),
        "exact_role_content_overlap": summarize(contents, all_dev_contents),
        "model_calls": 0, "holdout_scored": False, "labels_accessed": False,
        "split_changed": False, "independence_established": False,
        "limitations": [
            "Exact overlap can reflect shared distractors, not answer leakage.",
            "Set equality ignores duplicate occurrences and order.",
            "No paraphrase or semantic overlap check; no answer-source labels accessed.",
            "Do not use this aggregate audit to tune retrieval or change the frozen split.",
        ],
    }


def audit_evidence_labels(rows, development, holdout):
    """Separate evaluator-only governance check; never a model or strategy input."""
    dev, held = set(development), set(holdout)
    if (len(dev) != len(development) or len(held) != len(holdout)
            or dev & held or not dev or not held):
        raise ValueError("invalid cohorts")
    seen, histories, evidence = set(), {}, {}
    for row in rows:
        qid = row["question_id"]
        if qid in seen or qid not in dev | held:
            raise ValueError("unexpected or repeated case")
        seen.add(qid)
        mapping = defaultdict(list)
        for sid, turns in zip(row["haystack_session_ids"], row["haystack_sessions"], strict=True):
            if not isinstance(sid, str) or not sid:
                raise ValueError("invalid source")
            mapping[sid].append(fingerprint(turns))
        labels = row["answer_session_ids"]
        if (not mapping or not isinstance(labels, list)
                or len(set(labels)) != len(labels)
                or any(not isinstance(sid, str) or len(mapping.get(sid, ())) != 1 for sid in labels)):
            raise ValueError("ambiguous evidence inventory")
        histories[qid] = {value for group in mapping.values() for value in group}
        evidence[qid] = {mapping[sid][0] for sid in labels}
    if seen != dev | held:
        raise ValueError("incomplete case inventory")

    dev_all = set().union(*(histories[qid] for qid in dev))
    dev_gold = set().union(*(evidence[qid] for qid in dev))
    nonempty = {qid for qid in held if evidence[qid]}
    pairs = [(d, h) for d in dev for h in held if family(d) == family(h)]
    def summarize(target):
        return {
            "holdout_evidence_cases_with_any_match": sum(bool(evidence[h] & target) for h in nonempty),
            "holdout_evidence_cases_with_all_matches": sum(evidence[h] <= target for h in nonempty),
            "matched_evidence_fingerprints_per_case_sum": sum(len(evidence[h] & target) for h in nonempty),
        }
    return {
        "schema": "v8-cohort-evidence-audit/1",
        "development_cases": len(dev), "holdout_cases": len(held),
        "holdout_cases_with_nonempty_evidence_labels": len(nonempty),
        "holdout_cases_with_empty_evidence_labels": len(held - nonempty),
        "holdout_unique_evidence_fingerprints_per_case_sum": sum(len(evidence[h]) for h in held),
        "holdout_evidence_in_any_development_history": summarize(dev_all),
        "holdout_evidence_in_development_labeled_evidence": summarize(dev_gold),
        "related_pairs": len(pairs),
        "related_pairs_with_nonempty_holdout_evidence": sum(bool(evidence[h]) for d, h in pairs),
        "related_pairs_holdout_evidence_in_paired_dev_history": sum(bool(evidence[h] & histories[d]) for d, h in pairs),
        "related_pairs_holdout_evidence_in_paired_dev_evidence": sum(bool(evidence[h] & evidence[d]) for d, h in pairs),
        "related_pairs_dev_evidence_in_paired_holdout_history": sum(bool(evidence[d] & histories[h]) for d, h in pairs),
        "model_calls": 0, "holdout_scored": False, "source_labels_accessed": True,
        "answer_text_accessed": False, "split_changed": False, "independence_established": False,
        "limitations": [
            "Counts exact user/assistant role-content fingerprints only.",
            "Shared evidence means potential exposure, not proof of tuning or answer leakage.",
            "No original questions, answers, IDs, fingerprints, or per-case outcomes leave evaluator.",
            "No use for strategy selection, subset selection, or scoring.",
        ],
    }


class AuditTest(unittest.TestCase):
    def row(self, qid, sid, content):
        return {"question_id": qid, "haystack_session_ids": [sid],
                "haystack_sessions": [[{"role": "user", "content": content}]]}

    def test_exact_content_with_new_id_and_family(self):
        rows = [self.row("x", "s1", "a"), self.row("x_abs", "s2", "a"),
                self.row("y", "s1", "b")]
        result = audit(rows, ["x"], ["x_abs", "y"])
        self.assertEqual(result["cross_cohort_families"], 1)
        self.assertEqual(result["exact_role_content_overlap"]["related_pairs_with_overlap"], 1)
        self.assertEqual(result["source_id_overlap"]["related_pairs_with_overlap"], 0)
        self.assertEqual(result["source_id_overlap"]["unrelated_holdout_cases_with_any_development_overlap"], 1)
        self.assertFalse(result["independence_established"])

    def test_reject_incomplete_or_duplicate_cases(self):
        row = self.row("x", "s1", "a")
        for rows in ([row], [row, row]):
            with self.assertRaises(ValueError):
                audit(rows, ["x"], ["y"])

    def test_role_and_order_matter(self):
        a = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
        self.assertNotEqual(fingerprint(a), fingerprint(list(reversed(a))))
        self.assertEqual(fingerprint(a), fingerprint([dict(t, unrelated="ignored") for t in a]))


    def test_evidence_label_audit_distinguishes_distractor_overlap(self):
        def row(qid, items, labels):
            return {"question_id": qid, "haystack_session_ids": [s for s, _ in items],
                    "haystack_sessions": [[{"role": "user", "content": t}] for _, t in items],
                    "answer_session_ids": labels}
        rows = [row("x", [("a", "fact"), ("b", "distractor")], ["a"]),
                row("x_abs", [("c", "fact")], ["c"]),
                row("y", [("d", "distractor"), ("e", "new")], ["e"]),
                row("z", [("f", "distractor")], ["f"]),
                row("empty", [("g", "new")], [])]
        result = audit_evidence_labels(rows, ["x"], ["x_abs", "y", "z", "empty"])
        self.assertEqual(result["holdout_cases_with_nonempty_evidence_labels"], 3)
        self.assertEqual(result["holdout_evidence_in_any_development_history"]["holdout_evidence_cases_with_any_match"], 2)
        self.assertEqual(result["holdout_evidence_in_development_labeled_evidence"]["holdout_evidence_cases_with_any_match"], 1)
        self.assertEqual(result["related_pairs_holdout_evidence_in_paired_dev_evidence"], 1)
        self.assertFalse(result["answer_text_accessed"])
        rows[1]["answer_session_ids"] = ["missing"]
        with self.assertRaises(ValueError):
            audit_evidence_labels(rows, ["x"], ["x_abs", "y", "z", "empty"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--data", type=Path)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--evidence-label-audit", action="store_true",
                        help="evaluator-only aggregate source-label overlap, never QA scoring")
    args = parser.parse_args()
    if args.self_test:
        result = unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(AuditTest))
        return 0 if result.wasSuccessful() else 2
    try:
        if args.data is None:
            raise ValueError("data required")
        manifest = verify_protocol(PROTOCOL_DIR)
        if (args.data.stat().st_size != manifest["dataset_bytes"]
                or sha(args.data) != manifest["dataset_sha256"]):
            raise ValueError("data identity mismatch")
        split = _pinned_json(PROTOCOL_DIR / "split.json", manifest["artifacts"]["split.json"])
        # JSON parsing loads the public file in evaluator memory, but audit only
        # accesses question_id, session IDs, session role and content fields; the
        # explicit evaluator-only mode also reads answer_session_ids, not answer text.
        with args.data.open(encoding="utf-8") as handle:
            runner = audit_evidence_labels if args.evidence_label_audit else audit
            report = runner(json.load(handle), split["development"], split["holdout"])
        report["dataset_sha256"] = manifest["dataset_sha256"]
        report["split_sha256"] = manifest["artifacts"]["split.json"]
        print(json.dumps(report, sort_keys=True))
        return 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        # Do not expose raw values or local paths on failure.
        print(json.dumps({"schema": "v8-cohort-source-audit/1", "valid": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
