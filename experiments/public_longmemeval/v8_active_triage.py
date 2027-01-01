"""Offline R12 diagnosis. Run python -m experiments.public_longmemeval.v8_active_triage [--coverage-only] [job.log ...].

Use one job, or pipe its raw logs via stdin. Coverage flags refer to labelled turns,
not semantic sufficiency. Cost deltas sum Reader/retrieval usage, excluding judge.
"""
import fileinput
import json
import math
import re
import sys
from collections import Counter, defaultdict
from hashlib import sha256

from .v8_preflight import MANIFEST_SHA256, PROTOCOL_DIR
from .public_retrieval import DATASET_SHA256

ARMS = ("bm25", "bm25_full", "active")
PAIRS = (("active", "bm25"), ("active", "bm25_full"), ("bm25_full", "bm25"))
COST = ("calls", "input", "output", "scanned", "retrieval_ms", "ms")
VERDICTS = ("yes", "no", "no_delivery", "unresolved")
LINE = re.compile(r"^(?:[^\t]+\t[^\t]+\t)?(?:\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d)\s+)?"
                  r"ACTIVE_(COVERAGE|VERDICT|CONTROL|RESULT)\s+(.+)$")


def check(ok):
    if not ok:
        raise ValueError("invalid diagnostic input")


def read(lines, coverage_only, cohort=None):
    seals = {}
    coverage, verdicts = {}, {}
    for line in lines:
        match = LINE.match(line.lstrip("\ufeff \t"))
        if not match:
            continue
        kind, raw = match.groups()
        row = json.loads(raw)
        if kind in ("CONTROL", "RESULT"):
            checksum = row["prediction_sha"]
            check(kind not in seals and row["dataset"] == DATASET_SHA256
                  and re.fullmatch(r"[0-9a-f]{64}", checksum))
            seals[kind] = checksum
            continue
        key = row["case_id"]
        table = coverage if kind == "COVERAGE" else verdicts
        check(re.fullmatch(r"case-[0-9a-f]{24}", key) and key not in table)
        check(set(row["arms" if kind == "COVERAGE" else "verdicts"]) == set(ARMS))
        table[key] = row if kind == "COVERAGE" else row["verdicts"]
    check(len(coverage) == 50 and (verdicts.keys() <= coverage.keys() if coverage_only
                                   else verdicts.keys() == coverage.keys()))
    check(sum(r["abstain"] for r in coverage.values()) == 6)
    check(sum(r["required"] for r in coverage.values()) == 79)
    if cohort is not None:
        check(set(coverage) == cohort and "CONTROL" in seals and (coverage_only or "RESULT" in seals))
    check(len(set(seals.values())) <= 1)
    return coverage, {} if coverage_only else verdicts, seals.get("CONTROL")


def validate(row, verdict):
    n, v = row["required"], row["visible"]
    check(type(n) is type(v) is int and 0 <= v <= n and row["abstain"] is (n == 0))
    arms = row["arms"]
    check(arms["bm25"]["initial_hits"] == arms["active"]["initial_hits"])
    for name, a in arms.items():
        limit = 2 if name == "active" else 1
        check(all(type(a[k]) is int and a[k] >= 0 for k in (*COST[:4], "probes")))
        check(all(type(a[k]) in (int, float) and math.isfinite(a[k]) and a[k] >= 0 for k in COST[4:]))
        check(a["calls"] <= limit and a["probes"] < limit and a["retrieval_ms"] <= a["ms"])
        check(a["calls"] <= a["input"] <= 1024 * a["calls"] and a["output"] <= 64 * a["calls"])
        for prefix in ("initial", "sent", "cited"):
            hits = a[prefix + "_hits"]
            check(type(hits) is int and 0 <= hits <= v)
            check(a[prefix + "_complete"] == int(n > 0 and hits == n))
        check(a["cited_hits"] <= a["sent_hits"])
        if a["calls"] == limit:
            check(a["sent_hits"] >= a["initial_hits"] if a["probes"]
                  else a["sent_hits"] == a["initial_hits"])
        else:
            check(a["sent_hits"] == 0)
        check(a["status"] in ("hypothesis", "abstain", "partial", "invalid"))
        delivered = a["status"] in ("hypothesis", "abstain")
        check(not delivered or a["calls"] == limit)
        if verdict:
            check(verdict[name] in VERDICTS and (verdict[name] != "no_delivery") == delivered)
    active = arms["active"]
    check(active["state"] in ("sufficient", "missing", "conflict", "unknown"))
    check(not active["probes"] or active["state"] in ("missing", "conflict"))


def flags(row):
    a = row["arms"]["active"]
    if row["abstain"]:
        if a["probes"]:
            yield "probe_on_refusal"
        if a["status"] == "hypothesis":
            yield "proposal_on_refusal"
        return
    if row["visible"] < row["required"]:
        yield "visibility_limited"
    if a["state"] == "unknown":
        yield "review_unavailable"
    if not a["probes"]:
        if a["initial_hits"] < row["visible"] and a["state"] == "sufficient":
            yield "premature_stop_candidate"
        return
    if a["initial_complete"]:
        yield "probe_despite_complete"
    if a["calls"] < 2:
        yield "probe_without_final_read"
    elif a["sent_hits"] > a["initial_hits"]:
        yield "probe_added_labels"
        if a["sent_complete"]:
            yield "probe_completed_labels"
    else:
        yield "probe_no_label_gain"


def compare(coverage, verdicts, keys, new, base):
    delta, outcomes = Counter(), defaultdict(list)
    yes, unknown = Counter(), Counter({new: 0, base: 0})
    for key in keys:
        arms = coverage[key]["arms"]
        delta.update({k: arms[new][k] - arms[base][k] for k in COST})
        if verdicts:
            before, after = verdicts[key][base], verdicts[key][new]
            for arm in (new, base):
                yes[arm] += verdicts[key][arm] == "yes"
                unknown[arm] += verdicts[key][arm] == "unresolved"
            if "unresolved" in (before, after):
                outcome = "unresolved"
            # Non-delivery cannot earn a yes. Unknown judgements stay unpaired.
            elif (before == "yes") != (after == "yes"):
                outcome = "repair" if after == "yes" else "regression"
            else:
                outcome = "both_yes" if after == "yes" else "neither_yes"
            outcomes[outcome].append(key)
    result = dict(n=len(keys), extra={k: round(delta[k], 3) for k in COST})
    if verdicts:
        counts = {k: len(ids) for k, ids in outcomes.items()}
        n, either = len(keys), counts.get("unresolved", 0)
        resolved, both = n - either, unknown.total() - either
        repaired, lost = counts.get("repair", 0), counts.get("regression", 0)
        shared = counts.get("both_yes", 0)
        # For full-sample bounds keep known results even on one-sided unresolved pairs.
        diff = yes[new] - yes[base]
        result.update(counts=counts,
                      unresolved=dict(by_arm=dict(unknown), either=either, both=both, one_only=either - both),
                      resolved_pairs=dict(n=resolved, yes={new: shared + repaired, base: shared + lost},
                                          delta_pp=100 * (repaired - lost) / resolved if resolved else None),
                      full_delta_pp=dict(worst=100 * (diff - unknown[base]) / n,
                                         best=100 * (diff + unknown[new]) / n) if n else None,
                      changed={k: ids for k, ids in outcomes.items() if k in
                               ("repair", "regression", "unresolved")})
    return result


def observed_envelope(verdicts, keys):
    """Post-hoc envelope of existing predictions, never a deployable selector.

    No delivery is a failed outcome, while unresolved judgment is unknown.
    A known yes in any arm is sufficient for the observed lower envelope.
    """
    any_yes, unresolved_only = 0, 0
    unique = Counter({arm: 0 for arm in ARMS})
    for key in keys:
        decisions = verdicts[key]
        positive = [arm for arm in ARMS if decisions[arm] == "yes"]
        if positive:
            any_yes += 1
            if len(positive) == 1:
                unique[positive[0]] += 1
        elif "unresolved" in decisions.values():
            unresolved_only += 1
    return dict(n=len(keys), any_yes=any_yes,
                possible_any_yes=any_yes + unresolved_only,
                no_observed_yes=len(keys) - any_yes,
                resolved_without_yes=len(keys) - any_yes - unresolved_only,
                unique_yes=dict(unique))


def analyze(lines, coverage_only=False, cohort=None):
    coverage, verdicts, seal = read(lines, coverage_only, cohort)
    ids = sorted(coverage)
    groups = defaultdict(list)
    for key in ids:
        row = coverage[key]
        validate(row, verdicts.get(key))
        groups["refusal" if row["abstain"] else "answerable"].append(key)
        for flag in flags(row):
            groups[flag].append(key)
        if verdicts:
            for name, decision in verdicts[key].items():
                if decision in ("no_delivery", "unresolved"):
                    groups[name + "_" + decision].append(key)
            if verdicts[key]["active"] == "no" and row["arms"]["active"]["sent_complete"]:
                groups["complete_but_rejected"].append(key)
    result = dict(n=len(ids), prediction_sha=seal, judged=bool(verdicts), formal_gate=False, qa_accuracy=None,
                  counts={k: len(v) for k, v in groups.items()}, flags=dict(groups), pairs={})
    if verdicts:
        result["diagnostic"] = {a: dict(Counter(v[a] for v in verdicts.values())) for a in ARMS}
    initial_groups = {
        "initial_label_complete": [key for key in groups["answerable"]
                                   if coverage[key]["arms"]["bm25"]["initial_complete"]],
        "initial_label_incomplete": [key for key in groups["answerable"]
                                     if not coverage[key]["arms"]["bm25"]["initial_complete"]],
    }
    subsets_common = {"all": ids, "answerable": groups["answerable"],
                      "refusal": groups["refusal"], **initial_groups}
    if verdicts:
        result["observed_envelope"] = {
            k: observed_envelope(verdicts, selected) for k, selected in subsets_common.items()
        }
    for new, base in PAIRS:
        subsets = dict(subsets_common)
        if new == "active":
            subsets.update({k: v for k, v in groups.items() if k.startswith(("probe_", "premature_"))})
            if verdicts:
                subsets["labels_added_same_judgement"] = [
                    key for key in groups.get("probe_added_labels", ())
                    if verdicts[key][new] == verdicts[key][base] in ("yes", "no")]
        result["pairs"][new + "_minus_" + base] = {
            k: compare(coverage, verdicts, v, new, base) for k, v in subsets.items()}
    return result


def development():
    raw = (PROTOCOL_DIR / "manifest.json").read_bytes()
    check(sha256(raw).hexdigest() == MANIFEST_SHA256)
    name = "development.case-ids.json"
    ids = (PROTOCOL_DIR / name).read_bytes()
    check(sha256(ids).hexdigest() == json.loads(raw)["artifacts"][name])
    return set(json.loads(ids))


def main(argv):
    coverage_only = argv[:1] == ["--coverage-only"]
    try:
        with fileinput.input(files=argv[int(coverage_only):] or ["-"], encoding="utf-8") as lines:
            text = json.dumps(analyze(lines, coverage_only, development()), allow_nan=False, sort_keys=True)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError, OSError):
        print("Incomplete or invalid R12 diagnostic log.", file=sys.stderr)
        return 2
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
