"""Read-only checks before prediction and before labels return. No model calls.

Run after the pinned input verification. The pool hash ignores wall times and
covers ordered depth-eight inputs, not previous runs without an equivalent pin.
Only the digest goes to stdout. Keep predictions in the private runner directory.
"""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from .public_retrieval import sha

ARMS = ("bm25", "dense", "fusion")
INPUTS = ("development.case-ids.json", "queries.jsonl", "corpus.jsonl")


def _check(condition):
    if not condition:
        raise ValueError("blind cohort, candidate or budget audit failed")


def _unique(pairs):
    row = dict(pairs)
    _check(len(row) == len(pairs))
    return row


def _load(path, expected):
    body = path.read_bytes()
    _check(sha256(body).hexdigest() == expected)
    return json.loads(body, object_pairs_hook=_unique)


def pools(prepared, candidates):
    for name in ("split.json", "gold.evaluator-only.jsonl"):
        _check(not (prepared / name).exists())
    pins = {name: sha(prepared / name) for name in INPUTS}
    _check(candidates["inputs"] == pins)
    ids = _load(prepared / INPUTS[0], pins[INPUTS[0]])
    _check(len(ids) == len(set(ids)) == 50 and len(candidates["rows"]) == 50)
    found = set()
    with (prepared / INPUTS[1]).open(encoding="utf-8") as source:
        for line in source:
            query = json.loads(line, object_pairs_hook=_unique)
            _check(set(query) == {"case_id", "question", "question_date"})
            key = query["case_id"]
            if key in ids:
                _check(key not in found)
                found.add(key)
    _check(found == set(ids))
    ordered = []
    for key, row in zip(sorted(ids), candidates["rows"], strict=True):
        arms = row["arms"]["8"]
        _check(row["case_id"] == key and set(arms) == set(ARMS))
        for arm in ARMS:
            items = arms[arm]
            _check(type(items) is list and len(items) == len(set(items)) <= 8)
            _check(all(re.fullmatch(r"session-\d{4}\.t\d{4}", item) for item in items))
            ordered.append([key, arm, items])
    return sha256(json.dumps([pins, ordered], sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def receipts(candidates, predictions, candidate_sha):
    _check(predictions["retrieval_sha256"] == candidate_sha)
    total = Counter()
    for row, observed in zip(candidates["rows"], predictions["rows"], strict=True):
        _check(row["case_id"] == observed["case_id"])
        arms = observed["arms"]
        _check(set(arms) == {*ARMS, "no_memory"})
        for arm, item in arms.items():
            ids = [] if arm == "no_memory" else row["arms"]["8"][arm]
            calls, inp, out = (item[k] for k in ("calls", "input", "output"))
            _check(all(type(n) is int for n in (calls, inp, out)))
            _check((calls == 0 and inp == out == 0)
                   or (calls == 1 and 1 <= inp <= 256 and 0 <= out <= 48))
            _check(bool(calls) == (item["status"] in {"hypothesis", "abstain", "invalid", "empty"}))
            spans = item["spans"]
            _check(all(key in ids for key, _, _ in spans))
            _check(all(span in spans for span in item["cited"]))
            if arm != "no_memory" and calls:
                _check(spans and bool(item["cited"]) == (item["status"] == "hypothesis"))
            total.update(calls=calls, input=inp, output=out)
    _check(total["calls"] <= 200 and total == Counter(predictions["usage"]))


def main(prepared, candidates, candidate_sha, *after):
    frozen = _load(Path(candidates), candidate_sha)
    digest = pools(Path(prepared), frozen)
    if after:
        expected, path, prediction_sha = after
        _check(expected == digest)
        receipts(frozen, _load(Path(path), prediction_sha), candidate_sha)
    print(digest)


if __name__ == "__main__":
    main(*sys.argv[1:])
