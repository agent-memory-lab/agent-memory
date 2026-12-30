"""Post-hoc R10k two-shard audit, without models or raw evaluator data."""
import argparse
import ast
from collections import Counter
from hashlib import sha256
import json
from math import ceil, comb, isfinite
from pathlib import Path
import random
import re

ARMS = ("control", "guided")
VIEWS = ("full", "cited", "correctness")
SELECTION = "6dfb80c17c4d3d61e8e30b62e6a5e1ae2232cc6129e7df5bf65ab21f64f7d8fd"
SHA = r"[0-9a-f]{64}"
LINE = re.compile(r"^(?:[^\t]+\t[^\t]+\t)?(?:\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d)\s+)?"
                  r"(APPEND_(?:CONTROL|REAL)_[A-Z_]+)\s+(.+)$")


def need(ok):
    if not ok:
        raise ValueError("incomplete or inconsistent append diagnostic")


def markers(lines):
    out = {}
    for line in lines:
        match = LINE.match(line.lstrip("\ufeff \t"))
        if match:
            out.setdefault(match[1], []).append(match[2])
    return out


def one(m, key):
    need(len(m.get(key, [])) == 1)
    return m[key][0]


def rows(m, key):
    result = {}
    for raw in m.get(key, []):
        r = json.loads(raw)
        k = r["case_id"]
        need(re.fullmatch(r"case-[0-9a-f]{24}", k) and k not in result)
        result[k] = r
    return result


def pack_group(p):
    if p["same_packet"]:
        need(p["append_only"] == p["direct_only"] == 0)
        return "identical"
    if p["append_only"] == p["direct_only"] == 0:
        return "order_only"
    return "membership_changed"


def view(a, name):
    v = a["views"][name]
    if v is None:
        return "not_applicable"
    need(v["verdict"] in ("yes", "no", "unresolved"))
    return v["verdict"]


def supported_state(row, arm):
    """False in supported_correct is not necessarily a determined failure."""
    a = row["arms"][arm]
    need(not row["abstain"])
    if a["strict"] == "no":
        return "no"
    need(a["strict"] in ("yes", "unresolved"))
    v = [view(a, name) for name in ("full", "cited")]
    need(all(x in ("yes", "no", "unresolved") for x in v))
    if "no" in v:
        return "no"
    return "yes" if a["strict"] == "yes" and v == ["yes", "yes"] else "unresolved"


def paired(pairs):
    """Known paired transitions; bounds include every unresolved pair."""
    pairs = list(pairs)
    need(all(len(p) == 2 and all(x in ("yes","no","unresolved") for x in p) for p in pairs))
    n = len(pairs)
    if not n:
        return {"n": 0}
    c = Counter(pairs)
    repair, regression = c["no", "yes"], c["yes", "no"]
    unknown = sum(v for k, v in c.items() if "unresolved" in k)
    yes = [sum(v for k, v in c.items() if k[i] == "yes") for i in (0, 1)]
    u = [sum(v for k, v in c.items() if k[i] == "unresolved") for i in (0, 1)]
    diff = yes[1] - yes[0]
    discordant = repair + regression
    pvalue = min(1.0, 2 * sum(comb(discordant, i) for i in range(min(repair, regression)+1))
                 / 2**discordant)
    out = dict(n=n, known_yes=dict(zip(ARMS, yes)),
               unresolved_by_arm=dict(zip(ARMS, u)), unresolved_pairs=unknown,
               resolved_pairs=n-unknown, repairs=repair, regressions=regression,
               delta_bounds_pp=[100*(diff-u[0])/n, 100*(diff+u[1])/n],
               resolved_only_mcnemar_p=pvalue)
    # Question-level exploratory interval, not dialogue-level acceptance.
    if not unknown:
        d = [int(b == "yes") - int(a == "yes") for a, b in pairs]
        rng = random.Random(20261230)
        draws = sorted(100*sum(rng.choices(d, k=n))/n for _ in range(10000))
        out["paired_question_bootstrap_95_pp"] = [draws[250], draws[9749]]
    return out



def reader_metrics(rs, arm):
    """Logical cost per policy; Reader wall-time only, not end-to-end latency."""
    total = Counter()
    times = []
    statuses = Counter()
    supported = Counter()
    full = Counter()
    cited = Counter()
    for r in rs:
        a = r["arms"][arm]
        receipt = a["reader_usage"]
        logical = a["logical_reader_usage"]
        need(set(logical) == {"calls", "input", "output"})
        need(all(type(v) is int and v >= 0 for v in logical.values()))
        if receipt is None:
            need(not any(logical.values()))
        else:
            need(logical == {k: receipt[k] for k in logical}
                 and logical["calls"] == 1 and 0 < logical["input"] <= 2048
                 and 0 <= logical["output"] <= 64
                 and type(receipt["ms"]) in (int, float)
                 and isfinite(receipt["ms"]) and receipt["ms"] >= 0)
            times.append(receipt["ms"])
        total.update(logical)
        status = a["proposal_status"]
        need(status in ("absent", "invalid", "abstain", "hypothesis"))
        statuses[("refusal" if r["abstain"] else "answerable", status)] += 1
        if not r["abstain"]:
            supported[supported_state(r, arm)] += 1
            full[view(a, "full")] += 1
            cited[view(a, "cited")] += 1
    times.sort()
    q = lambda p: times[ceil(p * len(times)) - 1] if times else None
    tokens = total["input"] + total["output"]
    yes, unknown = supported["yes"], supported["unresolved"]
    return dict(n=len(rs), logical_reader_usage={k: total[k] for k in ("calls", "input", "output")},
                reader_only_latency_ms=dict(n=len(times), p50=q(.5), p95=q(.95)),
                answerable=sum(not r["abstain"] for r in rs),
                refusal_required=sum(r["abstain"] for r in rs),
                wrong_refusal=statuses["answerable", "abstain"],
                wrong_answer_on_refusal=statuses["refusal", "hypothesis"],
                answerable_proposals={s: statuses["answerable", s] for s in ("absent", "invalid", "abstain", "hypothesis")},
                refusal_proposals={s: statuses["refusal", s] for s in ("absent", "invalid", "abstain", "hypothesis")},
                full_support_answerable=dict(full), cited_support_answerable=dict(cited),
                supported_answerable_known_yes=yes, supported_answerable_unresolved=unknown,
                all_cohort_reader_tokens_per_supported_answerable_bounds=[
                    tokens / (yes + unknown) if yes + unknown else None,
                    tokens / yes if yes else None])


def physical_reader_metrics(rs):
    """Identical within-case prompts share physical inference, not policy cost."""
    physical = Counter()
    logical = Counter()
    for r in rs:
        seen = {}
        for arm in ARMS:
            a = r["arms"][arm]
            u = a["reader_usage"]
            logical.update(a["logical_reader_usage"])
            if u is None:
                continue
            key = a["prompt_sha256"]
            need(isinstance(key, str) and re.fullmatch(SHA, key))
            if key in seen:
                need(seen[key] == u)
            else:
                seen[key] = u
        expected = {k: sum(u[k] for u in seen.values()) for k in ("calls", "input", "output")}
        need(expected == r["physical_reader"])
        physical.update(expected)
    return dict(physical=dict(physical), logical=dict(logical),
                shared_savings={k: logical[k] - physical[k] for k in ("calls", "input", "output")})



def failure_partition(rs):
    """Post-hoc label coverage vs Reader status, never an online policy input.

    A complete labelled packet is not semantic sufficiency. A generation at
    the output cap is not a recorded finish reason. Keep unresolved distinct.
    """
    strata = ("whole", "packing_gap", "candidate_gap")
    result = {}
    common = Counter()
    for arm in ARMS:
        bins = {key: Counter() for key in strata}
        for r in rs:
            if r["abstain"]:
                continue
            a = r["arms"][arm]
            required, ranked, packed = r["required"], a["ranked_hits"], a["packed_hits"]
            need(all(type(v) is int for v in (required, ranked, packed))
                 and 0 <= packed <= ranked <= required and required > 0)
            group = "whole" if packed == required else (
                "packing_gap" if ranked == required else "candidate_gap")
            c = bins[group]
            status, verdict = a["proposal_status"], a["strict"]
            need(status in ("absent", "invalid", "abstain", "hypothesis")
                 and verdict in ("yes", "no", "unresolved"))
            c["n"] += 1
            c["strict_" + verdict] += 1
            c["supported_" + supported_state(r, arm)] += 1
            c["status_" + status] += 1
            c["hypothesis_wrong"] += int(status == "hypothesis" and verdict == "no")
            c["invalid_at_output_cap"] += int(
                status == "invalid" and a["logical_reader_usage"]["output"] == 64)
            c["full_no_cited_yes"] += int(
                view(a, "full") == "no" and view(a, "cited") == "yes")
        fields = ("n", "strict_yes", "strict_no", "strict_unresolved",
                  "supported_yes", "supported_no", "supported_unresolved",
                  "status_hypothesis", "status_abstain", "status_invalid", "status_absent",
                  "hypothesis_wrong", "invalid_at_output_cap", "full_no_cited_yes")
        result[arm] = {k: {f: c[f] for f in fields} for k, c in bins.items()}
    for r in rs:
        if r["abstain"]:
            continue
        a, b = (r["arms"][arm] for arm in ARMS)
        if all(x["packed_hits"] == r["required"] and x["strict"] == "no" for x in (a, b)):
            common[a["proposal_status"] + "/" + b["proposal_status"]] += 1
    return dict(by_arm=result, both_complete_both_wrong=dict(common),
                label_completeness_is_semantic_proof=False,
                output_cap_is_finish_reason=False)


def read_preflight(lines):
    m = markers(lines)
    need(one(m, "APPEND_CONTROL_FROZEN") == SELECTION)
    out = rows(m, "APPEND_CONTROL_CASE")
    summary = json.loads(one(m, "APPEND_CONTROL_RESULT"))
    need(len(out) == summary["n"] == 50 and sum(r["refusal"] for r in out.values()) == 6
         and sum(r["required"] for r in out.values()) == 79)
    return out


def read_shard(lines, shard, keys):
    m = markers(lines)
    out = rows(m, "APPEND_REAL_VERDICT")
    result = json.loads(one(m, "APPEND_REAL_RESULT"))
    digest = sha256(json.dumps(keys, separators=(",",":")).encode()).hexdigest()
    need(set(out) == set(keys[shard::2]) and len(out) == result["n"] == 25
         and result["cohort_sha"] == digest and result["shard"] == shard
         and result["experiment"] == "R12-R10k"
         and result["judge_input_limit"] == 3072 and result["judge_output_limit"] == 256
         and result["formal_gate"] is False
         and result["comparable_to_historical_768"] is False
         and re.fullmatch(SHA, result["prediction_sha"]))
    for key in ("APPEND_REAL_PREDICTIONS", "APPEND_REAL_REPLAY_VERIFIED"):
        s, digest, usage = one(m, key).split(" ", 2)
        need(int(s) == shard and digest == result["prediction_sha"]
             and ast.literal_eval(usage) == result["reader_usage"])
    s, digest, count = one(m, "APPEND_REAL_BATCH").split()
    need(int(s) == shard and re.fullmatch(SHA, digest)
         and int(count) == result["distinct_judge_requests"] <= 150)
    total = Counter()
    for r in out.values():
        need(set(r["arms"]) == set(ARMS))
        total.update(r["physical_reader"])
        for arm, a in r["arms"].items():
            status = "abstain" if r["abstain"] else "hypothesis"
            need(a["strict"] == (view(a, "correctness") if a["proposal_status"] == status else "no"))
            if not r["abstain"]:
                need(a["supported_correct"] is (supported_state(r, arm) == "yes"))
    need(dict(total) == result["reader_usage"] and total["calls"] <= 50)
    return out, result


def analyze(preflight, shard0, shard1):
    p = read_preflight(preflight)
    keys = sorted(p)
    a, ra = read_shard(shard0, 0, keys)
    b, rb = read_shard(shard1, 1, keys)
    allrows = a | b
    groups = {"all": []}
    for k in keys:
        before, r = p[k], allrows[k]
        packet = before["budgets"]["2048"]
        need(r["experiment"] == "R12-R10k" and r["arm_mapping"] == {"control":"direct","guided":"append"}
             and r["abstain"] is before["refusal"] and r["required"] == before["required"]
             and r["packet_changed"] is (not packet["same_packet"]))
        for arm, name in zip(ARMS, ("direct", "append")):
            x = r["arms"][arm]
            need(x["ranked_hits"] == before["candidate_hits"] and x["packed_hits"] == packet[name+"_hits"]
                 and x["reader_usage"] is not None
                 and x["reader_usage"]["input"] == packet[name+"_tokens"])
        if packet["same_packet"]:
            x, y = (r["arms"][z] for z in ARMS)
            need(x["prompt_sha256"] == y["prompt_sha256"] and x["response_sha256"] == y["response_sha256"])
        groups["all"].append(r)
        groups.setdefault(pack_group(packet), []).append(r)
        groups.setdefault("label_gain" if packet["append_hits"] > packet["direct_hits"] else "no_label_gain", []).append(r)
    result = {}
    for g, rs in groups.items():
        result[g] = dict(strict=paired(tuple(r["arms"][z]["strict"] for z in ARMS) for r in rs),
                         supported=paired(tuple(supported_state(r,z) for z in ARMS) for r in rs if not r["abstain"]),
                         answerable=sum(not r["abstain"] for r in rs),
                         reader={arm: reader_metrics(rs, arm) for arm in ARMS},
                         physical_reader=physical_reader_metrics(rs))
    return dict(experiment="R12-R10k", formal_gate=False, groups=result,
                failure_partition=failure_partition(groups["all"]),
                prediction_sha=[ra["prediction_sha"],rb["prediction_sha"]],
                reader_usage=[ra["reader_usage"],rb["reader_usage"]],
                judge_usage=[ra["judge_usage"],rb["judge_usage"]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("preflight", "shard0", "shard1"):
        parser.add_argument(name, type=Path)
    a = parser.parse_args()
    print(json.dumps(analyze(*(getattr(a, name).read_text().splitlines() for name in
                              ("preflight", "shard0", "shard1"))), ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
