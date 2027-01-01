"""Independent scorer for one frozen development arm."""

import json
import sys
from hashlib import sha256
from pathlib import Path

from .public_retrieval import sha
from .v8_locked_score import _aggregate
from .v8_preflight import PROTOCOL_DIR, verify_protocol

# "fixed" means fixed source domain, including the existing locked refill.
MODES = ("fixed", "personal", "short", "both")


def inspect(row, modes=MODES):
    measurements = []
    for name in modes:
        proposal = row[name]
        spans = proposal["coords"]
        n = proposal["tokens"]
        valid = type(n) is int and n > 0
        if (
            (n is not None and not valid)
            or proposal["fit"] is not (valid and n <= 256)
            or type(spans) is not list
            or bool(spans) != proposal["fit"]
            or len({x[0] for x in spans}) != len(spans)
            or len(spans) > 8
        ):
            raise ValueError("invalid budget or coordinates")
        for key, start, end, size in spans:
            if (
                type(key) is not str
                or not key
                or not 0 <= start < end <= size
                or any(type(i) is not int for i in (start, end, size))
            ):
                raise ValueError("invalid original interval")
        measurements.append(
            (n, {s[0] for s in spans}, {k for k, a, b, size in spans if a == 0 and b == size})
        )
    for control, treatment in (("fixed", "personal"), ("short", "both")):
        if (row[control]["fit"] or row[control]["tokens"] is None) and row[control] != row[
            treatment
        ]:
            raise ValueError("replaced a feasible or absent attempt")
    if "guarded" in modes:
        before, after = row["personal"], row["guarded"]
        if after["coords"][: len(before["coords"])] != before["coords"]:
            raise ValueError("moved admitted interval")
        if not before["fit"] and any(
            after[k] != row["both"][k] for k in ("coords", "tokens", "fit")
        ):
            raise ValueError("unexpected fallback")
    if "wave" in modes:
        base = row["guarded"]
        for name in ("scope", "wave"):
            proposal = row[name]
            if proposal != base and (base["fit"] or base["tokens"] is None or not proposal["fit"]):
                raise ValueError("changed admitted, absent or blocked control")
    if "packed" in modes:
        wave, packed = row["wave"], row["packed"]
        n = len(wave["coords"])
        if packed != wave and (
            not wave["fit"]
            or packed["coords"][:n] != wave["coords"]
            or len(packed["coords"]) != n + 1
        ):
            raise ValueError("moved wave intervals")
    if "lossless_wave" in modes:
        wave, new = row["wave"], row["lossless_wave"]
        if new != wave and (
            row["guarded"]["fit"] or wave["fit"] or not new["fit"]
            or row["guarded"]["tokens"] is None
        ):
            raise ValueError("replaced a locked or feasible wave")
    return measurements


def score(path, expected, corpus, arm="bm25"):
    if arm not in ("bm25", "dense", "fusion"):
        raise ValueError("invalid arm")
    raw = Path(path).read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError("changed proposal")
    cohort = PROTOCOL_DIR / "development.case-ids.json"
    pins = verify_protocol(PROTOCOL_DIR)["artifacts"]
    rows = json.loads(raw)
    if (
        len(rows) != 50
        or sha(cohort) != pins[cohort.name]
        or {r["case_id"] for r in rows} != set(json.loads(cohort.read_bytes()))
    ):
        raise ValueError("development cohort drift")
    modes = MODES + ("guarded",) if "guarded" in rows[0] else MODES
    if "wave" in rows[0]:
        if "guarded" not in modes:
            raise ValueError("missing guarded control")
        modes += ("scope", "wave")
    if "packed" in rows[0]:
        if "wave" not in modes:
            raise ValueError("missing second wave")
        modes += ("packed",)
    if "lossless_wave" in rows[0]:
        if "packed" not in modes:
            raise ValueError("missing historical packed arm")
        modes += ("lossless_wave",)
    if any(
        (name in r) != (name in modes)
        for r in rows
        for name in ("guarded", "scope", "wave", "packed", "lossless_wave")
    ):
        raise ValueError("mixed protocol")
    counts = {r["case_id"]: {arm: inspect(r, modes)} for r in rows}
    totals, details, _, _ = _aggregate(counts, corpus, modes=modes)
    for row in details:
        print("COUNTS", json.dumps(row))
    print("SUMMARY", json.dumps(totals))


if __name__ == "__main__":
    score(*sys.argv[1:])
