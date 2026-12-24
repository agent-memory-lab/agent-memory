"""Score only frozen development coordinates, in a separate process after selection."""

import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

from .public_retrieval import DATASET_SHA256, sha, stable
from .v8_candidate_depth import labelled_turn_ids
from .v8_preflight import PROTOCOL_DIR, verify_protocol

POOL = "18914a2e89c00a354cc448ebe5916f20d78fb5a906630b7c2128467dd032b705"
ARMS = ("bm25", "dense", "fusion", "no_memory")
MODES = ("old", "minute", "fixed", "refill")


def inspect_arm(row, *, empty=False):
    """Return per-mode (cost, source set, whole-turn set), never infer missing data."""
    if row == {} and not empty:
        return [(None, set(), set()) for _ in MODES]
    if set(row) != {"costs", "fixed", "refill"} or len(row["costs"]) != 4:
        raise ValueError("invalid measurement")
    old, minute, fixed, refill = row["costs"]
    if (any(type(n) is not int or n < 1 for n in row["costs"])
            or fixed > minute or (fixed <= 256 < refill) or (fixed > 256 and refill != fixed)):
        raise ValueError("invalid locked costs")
    base, added = row["fixed"], row["refill"]
    if (not isinstance(base, list) or not isinstance(added, list)
            or added[:len(base)] != base or not len(base) <= len(added) <= len(base) + 1
            or len(added) > 8 or len({item[0] for item in added}) != len(added)
            or (not empty and not base) or (empty and (added or len(set(row["costs"])) != 1))
            or (fixed > 256 and added != base)):
        raise ValueError("invalid locked coordinates")
    for i, (_, a, b, size) in enumerate(added):
        if (any(type(n) is not int for n in (a, b, size)) or not 0 <= a < b <= size
                or (i >= len(base) and (a != 0 or b != size))):
            raise ValueError("invalid evidence interval")
    result = []
    for cost, spans in zip(row["costs"], (base, base, base, added), strict=True):
        sent = spans if cost <= 256 else []
        result.append((cost, {s[0] for s in sent}, {k for k, a, b, n in sent if a == 0 and b == n}))
    return result


def score(path, expected, corpus):
    payload = Path(path).read_bytes()
    if sha256(payload).hexdigest() != expected:
        raise ValueError("changed frozen selection")
    saved = json.loads(payload)
    rows = saved["rows"]
    pins = verify_protocol(PROTOCOL_DIR)["artifacts"]
    cohort = PROTOCOL_DIR / "development.case-ids.json"
    if (saved["pool"] != POOL or sha(cohort) != pins[cohort.name]
            or set(rows) != set(json.loads(cohort.read_bytes())) or len(rows) != 50
            or any(set(r) != set(ARMS) for r in rows.values())):
        raise ValueError("not the pinned development population")
    checked = {k: {a: inspect_arm(r[a], empty=a == "no_memory") for a in ARMS}
               for k, r in rows.items()}
    totals, details, answerable, annotations = _aggregate(checked, corpus)
    for row in details:
        print("LOCKED_COUNTS", json.dumps(row))
    print("LOCKED_SUMMARY", json.dumps(dict(coordinates_sha256=expected, ordered_pool_sha256=POOL,
          answerable=answerable, annotations=annotations, arms=totals, reader_model_calls=0)))


def _aggregate(checked, corpus, *, modes=MODES):
    if sha(corpus) != DATASET_SHA256:
        raise ValueError("dataset mismatch")
    totals = {a: {m: Counter() for m in modes} for a in next(iter(checked.values()))}
    answerable = annotations = 0
    details = []
    for raw in json.loads(Path(corpus).read_bytes()):
        key = "case-" + stable(raw["question_id"])[:24]
        if key not in checked:
            continue
        case = checked.pop(key)
        abstain = "_abs" in raw["question_id"]
        gold, lost = (set(), 0) if abstain else labelled_turn_ids(raw)
        if lost or (not abstain and not gold):
            raise ValueError("incomplete turn mapping")
        answerable += int(not abstain)
        annotations += len(gold)
        for arm, measurements in case.items():
            changes = []
            for mode, (tokens, sources, whole) in zip(modes, measurements, strict=True):
                fit = tokens is not None and tokens <= 256
                complete = bool(gold) and gold <= whole
                totals[arm][mode].update(
                    fit=int(fit), eligible_tokens=tokens if fit else 0, missing=int(tokens is None),
                    abstain_fit=int(abstain and fit), touched=len(sources & gold),
                    whole=len(whole & gold), all_whole=int(complete),
                )
                changes.append([tokens, len(sources & gold), len(whole & gold), int(complete)])
            details.append([key[5:13], arm, changes])
    if checked or (answerable, annotations) != (44, 79):
        raise ValueError("invalid score denominator")
    return totals, details, answerable, annotations


if __name__ == "__main__":
    score(*sys.argv[1:])
