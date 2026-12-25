"""Additional blind arms for the frozen four-way meter. One separately reported follow-up.

Require exact parity with all 200 previously scored control records. The
no-memory control is unchanged. Score new coordinates in a separate process.
"""

import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

from .public_retrieval import sha
from .v8_firsthand_probe import SHORT, from_attempt, metering
from .v8_gap_probe import propose
from .v8_locked_score import ARMS, POOL, inspect_arm

LOCKED = "405df49742ea93b6565250153301aea76ff1f71761211d620c999a4e56566bb9"


# Frozen 51590822135. All three original retrieval arms must remain identical.
GUARDED = {
    "bm25": "8d9d8229da3f81c5070d261ef0241363c62ccbba24e09002cb6d0927fe0e0133",
    "dense": "69f6d0d5db469b1ebd25d6ccfd5da8effeac0c51ba2d72f0a2031d4ed09aef67",
    "fusion": "87b12b578069b5b3ae76e1033b385aba1bfc272862f2bf97b115b3b5357cb2ef",
}


# Historical 51720114163: the new arm may not perturb any old coordinate.
GAP_CONTROL = {
    "bm25": "2434be8cfa25ca61044acd771ef0849f86e6eb9bb7afaf3496b6376091797add",
    "dense": "284edcd0e804c85588e9c59eb22aaef0cf0d9735efc71c10b40011767cd22476",
    "fusion": "1c1df0590237e2ec694a9ff2471a80e48b3676ceb426e46ac57b628b62ab9afc",
}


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

    def grouped_render(q, date, groups):
        wire = shorter(q, date, groups)
        prefix = "<|im_start|>system\n" + SHORT + "<|im_end|>"
        if not wire.startswith(prefix):
            raise ValueError("grouped system drift")
        instruction = (
            SHORT + " e=[[time,[[id,text] or [id,role,text],...]],...]."
        )
        return wire.replace(SHORT, instruction, 1)
    artifact, cases = causal.validate_retrieval(prepared, candidates, digest)
    ordered = pools(prepared, artifact)
    rows = verify_controls(controls, [q["case_id"] for q, _ in cases], ordered)
    arms = {name: [] for name in ARMS if name != "no_memory"}
    diagnostics = {name: Counter() for name in arms}
    for (query, record), ranked in zip(cases, artifact["rows"], strict=True):
        key = query["case_id"]
        if key != ranked["case_id"]:
            raise ValueError("case order drift")
        for name, results in arms.items():
            ids = ranked["arms"]["8"][name]
            result = from_attempt(query, record, ids, rows[key][name], count, shorter, True)
            audit = {}
            extra = propose(
                query, record, ids, result["guarded"], shorter, count,
                exploratory=True, audit=audit, grouped_render=grouped_render,
            )
            counters = diagnostics[name]
            counters[audit["status"]] += 1
            if audit["status"] == "measured":
                counters["scope:" + audit["scope"]["reason"]] += 1
                counters["wave:" + audit["wave"]["reason"]] += 1
                if extra["scope"]["fit"] and not extra["wave"]["fit"]:
                    counters["lost_fit:" + audit["wave"]["reason"]] += 1
                    if audit["wave"]["required"] > audit["scope"]["required"]:
                        counters["lost_fit:more_required"] += 1
            results.append(dict(case_id=key, **result, **extra))
    if (
        sha(candidates) != digest
        or pools(prepared, artifact) != POOL
        or sha(Path(controls)) != LOCKED
    ):
        raise ValueError("changed pool or control")
    output.mkdir(mode=0o700)
    for name, results in arms.items():
        original = [
            {k: v for k, v in row.items() if k not in ("scope", "wave", "packed", "lossless_wave")}
            for row in results
        ]
        if sha256(json.dumps(original, sort_keys=True).encode()).hexdigest() != GUARDED[name]:
            raise ValueError("guarded control drift")
        history = [{k: v for k, v in row.items() if k != "lossless_wave"} for row in results]
        if sha256(json.dumps(history, sort_keys=True).encode()).hexdigest() != GAP_CONTROL[name]:
            raise ValueError("historical gap arm drift")
        wire = json.dumps(results, sort_keys=True).encode()
        pin = sha256(wire).hexdigest()
        with (output / (name + ".json")).open("xb") as handle:
            handle.write(wire)
        (output / (name + ".sha")).write_bytes(pin.encode())
        print("GAP_FROZEN", name, pin, len(results))
        print("GAP_DIAGNOSTICS", name, json.dumps(diagnostics[name], sort_keys=True))


if __name__ == "__main__":
    replay(*sys.argv[1:])
