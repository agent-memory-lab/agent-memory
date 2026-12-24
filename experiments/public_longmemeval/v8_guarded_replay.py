"""Additional blind arms for the frozen four-way meter. No second retrieval.

Require exact parity with all 200 previously scored control records. The
no-memory control is unchanged. Score new coordinates in a separate process.
"""

import json
import sys
from hashlib import sha256
from pathlib import Path

from .public_retrieval import sha
from .v8_firsthand_probe import from_attempt, metering
from .v8_locked_score import ARMS, POOL, inspect_arm

LOCKED = "405df49742ea93b6565250153301aea76ff1f71761211d620c999a4e56566bb9"


def verify_controls(path, cases, pool_digest):
    wire = Path(path).read_bytes()
    if sha256(wire).hexdigest() != LOCKED or pool_digest != POOL:
        raise ValueError("historical control drift")
    frozen = json.loads(wire)
    rows = frozen["rows"]
    if (
        len(rows) != 50
        or frozen["pool"] != POOL
        or set(rows) != set(cases)
        or any(set(r) != set(ARMS) for r in rows.values())
    ):
        raise ValueError("missing control")
    for group in rows.values():
        for name, row in group.items():
            inspect_arm(row, empty=name == "no_memory")
    return rows


def replay(prepared, candidates, digest, tokenizer, controls, output):
    from . import v8_native_e5_causal_qa as causal
    from .v8_budget_audit import pools

    prepared, candidates, output = Path(prepared), Path(candidates), Path(output)
    count, shorter = metering(prepared, Path(tokenizer))
    artifact, cases = causal.validate_retrieval(prepared, candidates, digest)
    ordered = pools(prepared, artifact)
    rows = verify_controls(controls, [q["case_id"] for q, _ in cases], ordered)
    arms = {name: [] for name in ARMS if name != "no_memory"}
    for (query, record), ranked in zip(cases, artifact["rows"], strict=True):
        key = query["case_id"]
        if key != ranked["case_id"]:
            raise ValueError("case order drift")
        for name, results in arms.items():
            ids = ranked["arms"]["8"][name]
            result = from_attempt(query, record, ids, rows[key][name], count, shorter, True)
            results.append(dict(case_id=key, **result))
    if (
        sha(candidates) != digest
        or pools(prepared, artifact) != POOL
        or sha(Path(controls)) != LOCKED
    ):
        raise ValueError("changed pool or control")
    output.mkdir(mode=0o700)
    for name, results in arms.items():
        wire = json.dumps(results, sort_keys=True).encode()
        pin = sha256(wire).hexdigest()
        with (output / (name + ".json")).open("xb") as handle:
            handle.write(wire)
        (output / (name + ".sha")).write_bytes(pin.encode())
        print("GUARDED_FROZEN", name, pin, len(results))


if __name__ == "__main__":
    replay(*sys.argv[1:])
