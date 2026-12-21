"""Post-freeze development-only Reader capacity diagnostic.

Use full marked turns (with speaker prefix), only from the same authorized
candidate snapshot. This is label-assisted diagnosis, never a retrieval policy,
official semantic QA, or an authorized answer. No reference answer is rendered.
No raw text, label coordinates, or model response is exported.
"""
from collections import Counter
import json
from pathlib import Path
import re
import sys
from time import perf_counter

from . import v8_qwen_oracle as oracle

src, plan, multi = oracle.src, oracle.plan, oracle.multi
CAP, OUT = multi.CAP, multi.OUT
MAX_CALLS = 100


def render(question, spans, texts):
    evidence = []
    for key, start, end in spans:
        if key not in texts or not 0 <= start < end <= len(texts[key]):
            raise ValueError("invalid original interval")
        evidence.append(dict(id=key, start=start, end=end, text=texts[key][start:end]))
    return multi.MultiReader.render(json.dumps(dict(question=question, evidence=evidence),
                                                 ensure_ascii=False))


def parse(text, span_count):
    text = text.strip()
    if text == "ABSTAIN":
        return "abstain", None, ()
    match = re.fullmatch(r"([0-9]{1,4}(?:,[0-9]{1,4}){0,15}):[ \t]*([^\r\n]+)", text)
    if match is None:
        return "invalid", None, ()
    indices = tuple(int(i) for i in match[1].split(","))
    if len(set(indices)) != len(indices) or any(not 1 <= i <= span_count for i in indices):
        return "invalid", None, ()
    return "proposal", src.literal_digest(match[2]), indices


def self_test():
    assert parse("ABSTAIN", 2) == ("abstain", None, ())
    assert parse("1,2: Friday", 2)[2] == (1, 2)
    for bad in ("1,1: Friday", "0: Friday", "3: Friday", "1: Friday\n2: Saturday"):
        assert parse(bad, 2)[0] == "invalid"
    assert parse("1: Friday", 1)[1] == src.literal_digest("Friday")


def run(root, digest, data):
    self_test()
    frozen_path = root / "oracle-freeze.json"
    frozen = json.loads(frozen_path.read_bytes())
    source_path = root / "envelope-trace.json"
    source = json.loads(source_path.read_bytes())
    expected = plan.development_ids()
    if (src.sha(frozen_path) != digest or frozen["trace"] != src.sha(source_path)
            or frozen["schema"] != oracle.SCHEMA or frozen["model"] != multi.REV
            or frozen["calls"] != 0 or src.sha(data) != src.DATASET_SHA256
            or set(frozen["rows"]) != expected):
        raise ValueError("frozen diagnostic identity drift")
    pools = {row["case_id"]: row["rankers"] for row in source["rows"]}
    if set(pools) != expected or len(source["rows"]) != 50:
        raise ValueError("source cohort mismatch")
    count, predict, usage = multi.load(root / "qwen35")
    jobs = []
    totals = {ranker: Counter() for ranker in plan.RANKERS}
    for raw in json.loads(data.read_bytes()):
        cid = "case-" + src.stable(raw["question_id"])[:24]
        if cid not in pools:
            continue
        rankers = pools.pop(cid)
        gold = {} if "_abs" in raw["question_id"] else src.labels(raw)
        visible, texts = set(), {}
        needed = set(gold)
        for pool in rankers.values():
            needed.update(pool["source_digests"])
        cutoff = plan.timestamp(raw["question_date"])
        for s, (date, session) in enumerate(zip(raw["haystack_dates"], raw["haystack_sessions"], strict=True)):
            for i, turn in enumerate(t for t in session if t["role"] in ("user", "assistant")):
                k = f"session-{s:04d}.t{i:04d}"
                if k in needed:
                    texts[k] = turn["role"] + ": " + turn["content"]
                    if plan.timestamp(date) <= cutoff:
                        visible.add(k)
        for ranker, pool in rankers.items():
            t = totals[ranker]
            t["cases"] += 1
            if not gold:
                t["excluded_abstention"] += 1
                continue
            t["answerable"] += 1
            p = frozen["rows"][cid][ranker]
            ordered = p["ordered"]
            if (src.stable(raw["question"]) != pool["question_digest"]
                    or any(k not in visible or src.stable(texts[k]) != v
                           for k, v in pool["source_digests"].items())
                    or len(ordered) != len(set(ordered))
                    or not set(ordered) <= set(pool["source_digests"])):
                raise ValueError("source identity drift")
            if p["unsafe"] or not set(gold) <= set(ordered):
                t["excluded_unavailable"] += 1
                continue
            if not set(gold) <= visible:
                raise ValueError("future source in guarded pool")
            labelled = [(k, 0, len(texts[k])) for k in ordered if k in gold]
            for k, (a, b) in gold.items():
                if not 0 <= a < b <= len(texts[k]):
                    raise ValueError("label coordinate drift")
            target = render(raw["question"], labelled, texts)
            n = count(target)
            if n > CAP:
                t["labelled_whole_over_budget"] += 1
                continue
            blind = p["spans"]
            if any(k not in ordered for k, _, _ in blind):
                raise ValueError("native span outside guarded pool")
            control = render(raw["question"], blind, texts) if blind else None
            if (control is not None and not 0 < count(control) == p["tokens"] <= CAP
                    or control is None and p["tokens"]):
                raise ValueError("native exact count drift")
            jobs.append((cid, ranker, target, control, labelled, blind, gold,
                         src.literal_digest(raw["answer"])))
            t["paired_feasible"] += 1
    if pools or any(t["cases"] != 50 or t["answerable"] != 44 for t in totals.values()):
        raise ValueError("cohort drift")
    # Reserve both arms before dispatch, deduplicate identical prompts across
    # rankers. Only the diagnostic evaluator sees label-assisted coordinates.
    unique = {prompt for _, _, a, b, *_ in jobs for prompt in (a, b) if prompt is not None}
    if not unique or len(unique) > MAX_CALLS or any(not 0 < count(s) <= CAP for s in unique):
        raise ValueError("diagnostic reservation exceeded")
    cache, diffs = {}, {r: [] for r in plan.RANKERS}
    for cid, ranker, target, control, labelled, blind, gold, ref in jobs:
        t = totals[ranker]
        result = {}
        for arm, prompt, spans in (("native", control, blind), ("labelled", target, labelled)):
            if prompt is None:
                result[arm] = dict(status="no_plan", exact=0, input=0, output=0, full_cite=0)
                continue
            if prompt not in cache:
                started = perf_counter()
                reply = predict(prompt)
                cache[prompt] = (reply, round(1000 * (perf_counter() - started), 3))
            reply, ms = cache[prompt]
            status, pred, indices = parse(reply.text, len(spans))
            cited = [spans[i-1] for i in indices]
            result[arm] = dict(status=status, exact=int(bool(ref) and pred == ref),
                               input=reply.input_tokens, output=reply.output_tokens,
                               full_cite=src.coverage(cited, gold)["all_full"], ms=ms)
        for arm, rec in result.items():
            t.update({arm+"_calls": int(rec["input"] > 0),
                      arm+"_input": rec["input"], arm+"_output": rec["output"],
                      arm+"_exact": rec["exact"], arm+"_full_cite": rec["full_cite"],
                      arm+"_abstain": int(rec["status"]=="abstain"),
                      arm+"_no_plan": int(rec["status"]=="no_plan")})
        if ref:
            d = result["labelled"]["exact"] - result["native"]["exact"]
            diffs[ranker].append(d)
        print("LABELLED_QWEN_CASE", json.dumps(dict(case_id=cid, ranker=ranker,
                    comparable=bool(ref), arms=result), sort_keys=True), flush=True)
    if usage["calls"] != len(unique):
        raise ValueError("physical call accounting drift")
    comparisons = {r: dict(comparable=len(v), gain=v.count(1), loss=v.count(-1),
                           delta_pp=100*sum(v)/len(v), ci95_pp=multi.interval(v))
                   for r, v in diffs.items() if v}
    print("LABELLED_QWEN", json.dumps(dict(schema="v8-qwen-labelled-whole/1",
          scope="evaluator-only labelled full turns, not deployable or semantic QA",
          qa_accuracy=None, model=multi.REV, frozen=digest, usage=dict(usage),
          totals=totals, comparisons=comparisons), sort_keys=True), flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["self-test"]:
        self_test()
    else:
        root, digest, data = sys.argv[1:]
        run(Path(root), digest, Path(data))
