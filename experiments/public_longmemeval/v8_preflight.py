"""Read-only V8-01 inventory. Run with python -m experiments.public_longmemeval.v8_preflight.

The repository's custom split is pinned independently of the files under review.
Raw data and optional operator-pinned candidates and ledger are hashed as bytes
only. No labels are parsed and no model is loaded. A matching hash establishes
file identity only. It cannot establish candidate parity or cumulative spending.
"""

import argparse
import hashlib
import json
import re
from pathlib import Path

from .public_retrieval import DATASET_REVISION, DATASET_SHA256, SEED, sha, stable

PROTOCOL_DIR = Path(__file__).resolve().parent / "protocol"
MANIFEST_SHA256 = "1b051474726327bdf3c11e080e68e0a6b960980b049d4cc577805f574e8b579f"
COUNTS = {"development": 50, "holdout": 450, "smoke": 10}
BLIND_FILES = (
    "split.json", "corpus.jsonl", "queries.jsonl",
    *(f"{name}.case-ids.json" for name in COUNTS),
)


def _pinned_json(path, expected):
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != expected:
        raise ValueError("protocol digest mismatch")
    return json.loads(payload)


def _validate_split(split, lists):
    if split["seed"] != SEED:
        raise ValueError("unexpected selection seed")
    groups = {}
    for name, count in COUNTS.items():
        ids = lists[name]
        if (len(ids) != count or len(set(ids)) != count
                or any(not re.fullmatch(r"case-[0-9a-f]{24}", value) for value in ids)
                or ids != ["case-" + stable(value)[:24] for value in split[name]]):
            raise ValueError("invalid neutral cohort")
        groups[name] = set(ids)
    if groups["development"] & groups["holdout"] or not groups["smoke"] < groups["development"]:
        raise ValueError("invalid split membership")


def verify_protocol(directory):
    manifest = _pinned_json(directory / "manifest.json", MANIFEST_SHA256)
    if (manifest["dataset_revision"] != DATASET_REVISION
            or manifest["dataset_sha256"] != DATASET_SHA256):
        raise ValueError("runner dataset identity mismatch")
    pins = manifest["artifacts"]
    split = _pinned_json(directory / "split.json", pins["split.json"])
    groups = {}
    for name in COUNTS:
        filename = f"{name}.case-ids.json"
        groups[name] = _pinned_json(directory / filename, pins[filename])
    _validate_split(split, groups)
    return manifest


def _matches(path, expected):
    return (
        path.is_file() and path.stat().st_size > 0
        and isinstance(expected, str) and re.fullmatch("[0-9a-f]{64}", expected) is not None
        and sha(path) == expected
    )


def _prepared_matches(directory, manifest):
    # The generated manifest also records local runner metadata. Check its
    # declared input identities against the independent pins, not against itself.
    local = json.loads((directory / "manifest.json").read_bytes())
    identity = ("protocol", "dataset_revision", "dataset_sha256", "dataset_bytes")
    if any(local[key] != manifest[key] for key in identity):
        return False
    for name in BLIND_FILES:
        expected = manifest["artifacts"][name]
        if local["artifacts"][name] != expected or not _matches(directory / name, expected):
            return False
    return True


def _status(supplied, check):
    if not supplied:
        return "not_supplied"
    try:
        return "verified" if check() else "invalid"
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return "invalid"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--protocol", type=Path, default=PROTOCOL_DIR)
    parser.add_argument("--data", type=Path, help="raw LongMemEval-S cleaned file")
    parser.add_argument("--prepared", type=Path, help="prepared blind inputs directory")
    for kind in ("candidates", "ledger"):
        parser.add_argument(f"--{kind}", type=Path)
        parser.add_argument(f"--{kind}-sha256", help="digest from a separate trusted record")
    parser.add_argument("--require-inputs", action="store_true",
                        help="exit 2 if any of the four optional input groups is missing")
    args = parser.parse_args(argv)
    report = {"schema": "v8-input-inventory/1", "protocol_verified": False,
              "input_hashes_verified": False, "model_calls": 0,
              "quality_acceptance": False, "historical_controls_reproduced": False}
    try:
        manifest = verify_protocol(args.protocol)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        print(json.dumps(report))
        return 2

    checks = {
        "raw": _status(args.data is not None, lambda: (
            args.data.stat().st_size == manifest["dataset_bytes"]
            and _matches(args.data, DATASET_SHA256))),
        "blind": _status(
            args.prepared is not None, lambda: _prepared_matches(args.prepared, manifest),
        ),
    }
    for name in ("candidates", "ledger"):
        path, pin = getattr(args, name), getattr(args, name + "_sha256")
        checks[name] = _status(path is not None or pin is not None,
                               lambda p=path, h=pin: p is not None and _matches(p, h))
    complete = all(value == "verified" for value in checks.values())
    report.update(protocol_verified=True, manifest_sha256=MANIFEST_SHA256,
                  dataset_revision=DATASET_REVISION, cohorts=COUNTS,
                  input_hashes=checks, input_hashes_verified=complete)
    print(json.dumps(report, sort_keys=True))
    return 2 if "invalid" in checks.values() or (args.require_inputs and not complete) else 0


if __name__ == "__main__":
    raise SystemExit(main())
