"""Shadow-only host digest projection; no model generation or live delivery.

Reuse the exact native prompt packer and its frozen public-development scoring.
Only the text digest and source revision are removed from the model-facing
serialization. The original EvidenceRecord, reference map and host checks
remain unchanged. This measures packing, not semantic equivalence or QA.
"""
import argparse
from collections import Counter
import json
from pathlib import Path

from agent_memory.domain import canonical_json
from . import v8_window_reader_budget as budget

PROJECTION = "omit-host-digests/1"
BASE_PACKETS = "37c5242ff22575931aa7a146dbc32ddc6e655eb9c3e26e212bc0247174f5e38d"
_FIELDS = {"key", "source_id", "text", "text_sha256", "source_revision", "occurred_at"}


def project(prompt):
    system, sep, body = prompt.partition("INPUT_JSON=")
    if not sep or budget.UNSAFE.search(prompt):
        raise ValueError("invalid or unsafe native prompt")
    value = json.loads(body)
    if set(value) != {"contract", "evidence"} or type(value["evidence"]) is not list:
        raise ValueError("unexpected native packet")
    for record in value["evidence"]:
        if type(record) is not dict or set(record) != _FIELDS:
            raise ValueError("unexpected native evidence fields")
        del record["text_sha256"]
        del record["source_revision"]
    return system + sep + canonical_json(value)


def compare(prior, current):
    if (prior.get("protocol") != budget.PROTOCOL
            or prior.get("packets_sha256") != BASE_PACKETS
            or current.get("protocol") != budget.PROTOCOL
            or prior.get("excluded") != {"abstention": 6}
            or current.get("excluded") != prior["excluded"]
            or prior.get("labelled_turns") != 79
            or current.get("labelled_turns") != 79):
        raise ValueError("prior protocol mismatch")
    old = {r["case_id"]: r for r in prior["per_case"]}
    new = {r["case_id"]: r for r in current["per_case"]}
    if len(old) != 50 or len(new) != 50 or set(old) != set(new):
        raise ValueError("cohort mismatch")
    result = {}
    for cap in map(str, budget.CAPS):
        result[cap] = {}
        for arm in ("control", "semantic"):
            stats = Counter()
            for cid in sorted(old):
                a, b = old[cid], new[cid]
                if a["answerable"] != b["answerable"]:
                    raise ValueError("answerability drift")
                x, y = a["caps"][cap][arm], b["caps"][cap][arm]
                if not 0 <= y["input_tokens"] <= int(cap):
                    raise ValueError("projection exceeded cap")
                stats["cases"] += 1
                stats["prior_input_tokens"] += x["input_tokens"]
                stats["projected_input_tokens"] += y["input_tokens"]
                stats["prior_content_tokens"] += x["content_tokens"]
                stats["projected_content_tokens"] += y["content_tokens"]
                if a["answerable"]:
                    stats["answerable"] += 1
                    stats["prior_complete"] += bool(x["all_turns"])
                    stats["projected_complete"] += bool(y["all_turns"])
                    stats["repaired"] += not x["all_turns"] and bool(y["all_turns"])
                    stats["regressed"] += bool(x["all_turns"]) and not y["all_turns"]
            if stats["answerable"] != 44:
                raise ValueError("incomplete denominator")
            result[cap][arm] = dict(stats)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("collect", "score"))
    for name in ("prepared", "source", "ranked", "model", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("result", "data", "baseline"):
        parser.add_argument("--" + name, type=Path)
    a = parser.parse_args()
    count, content = budget.counter(a.model)
    def projected_count(prompt):
        return count(project(prompt))
    if a.command == "collect":
        if a.result or a.data or a.baseline or (a.prepared / "gold.evaluator-only.jsonl").exists():
            raise ValueError("gold and baseline scores must be isolated during collection")
        value = budget.collect(a.prepared, a.source, a.ranked, projected_count, content)
    else:
        if not a.result or not a.data or not a.baseline:
            raise ValueError("sealed result, evaluator data and baseline required")
        value = budget.score(a.prepared, a.source, a.ranked, a.result, a.data,
                             projected_count, content)
        prior = json.loads(a.baseline.read_text(encoding="utf-8"))
        value["projection"] = PROJECTION
        value["baseline_summary_sha256"] = budget.sha(a.baseline)
        value["projection_delta"] = compare(prior, value)
        print(json.dumps(value["projection_delta"]), flush=True)
    budget.dev.write_new(a.output, value)


if __name__ == "__main__":
    main()
