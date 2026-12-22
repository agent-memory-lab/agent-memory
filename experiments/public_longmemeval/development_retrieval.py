"""Gold-blind native vs BM25 matched-content development retrieval diagnostic.

This is a new protocol, not the upstream session baseline or a QA benchmark.
Only the pinned 50 development cases are eligible. Retrieval and scoring are
separate commands. No model providers, credentials, corpus text or answers
are written to the results. Use a fresh output path per run.
"""
from __future__ import annotations

import argparse
import asyncio
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime
import json
import math
from pathlib import Path
import platform
import subprocess
import tempfile
from time import perf_counter

PROTOCOL = "longmemeval-s-cleaned/development-matched-content/2"
ALIGNED_PROTOCOL = "longmemeval-s-cleaned/development-matched-content/5-turn-aligned"
WINDOW_MODES = ("raw", "turn-aligned")
ARMS = ("bm25-window", "native-default-no-model")
ITEM_LIMIT = 10
TOKEN_BUDGET = 2048
CHUNK_BUDGET = 512
ROOT = Path(__file__).resolve().parent


def merged_length(spans, length):
    """Union exact, half-open character spans; overlapping evidence counts once."""
    end = total = 0
    for lo, hi in sorted(spans):
        if type(lo) is not int or type(hi) is not int or not 0 <= lo < hi <= length:
            raise ValueError("invalid evidence span")
        total += max(0, hi - max(lo, end))
        end = max(end, hi)
    return total


def evidence_result(items, windows, estimator):
    """Bind selected text to exact source coordinates, then discard text."""
    if len(items) > ITEM_LIMIT:
        raise ValueError("item cap exceeded")
    ranking, spans = [], defaultdict(list)
    used = 0
    for item in items:
        ids = item["source_ids"]
        if len(ids) != 1 or ids[0] not in windows:
            raise ValueError("unmapped or ambiguous source window")
        wid = ids[0]
        source = windows[wid]
        body = source["text"]
        text = item["text"]
        span = item.get("source_span")
        if span is None:
            if text != body:
                raise ValueError("unproven source body")
            lo, hi = 0, len(body)
        else:
            if span.get("unit") != "characters" or item.get("source_chars") != len(body):
                raise ValueError("source span contract mismatch")
            lo, hi = span["start"], span["end"]
            if type(lo) is not int or type(hi) is not int or not 0 <= lo < hi <= len(body):
                raise ValueError("invalid source span")
            if body[lo:hi] != text:
                raise ValueError("source slice mismatch")
        used += estimator(text)
        spans[wid].append((lo, hi))
        sid = source["session_id"]
        if sid not in ranking:
            ranking.append(sid)
    if used > TOKEN_BUDGET:
        raise ValueError("estimated evidence budget exceeded")
    totals, covered = defaultdict(int), defaultdict(int)
    for wid, source in windows.items():
        sid = source["session_id"]
        length = len(source["text"])
        totals[sid] += length
        covered[sid] += merged_length(spans.get(wid, []), length)
    return {"ranking": ranking, "estimated_content_tokens": used,
            "delivered_items": len(items), "session_window_chars": dict(totals),
            "delivered_window_chars": dict(covered),
            "window_spans": dict(spans)}


def window_mode_for_run(run):
    mode = run.get("window_mode", "raw")
    if (run["protocol"], mode) not in ((PROTOCOL, "raw"), (ALIGNED_PROTOCOL, "turn-aligned")):
        raise ValueError("window mode/protocol mismatch")
    return mode


def turn_aligned_chunks(turns, *, prefix, token_budget):
    """Lossless greedy windows; prefer structured turn boundaries to hard cuts.

    The separator belongs to the next turn. Oversized turns still split.
    Boundaries derive from role/content records, not textual speaker headers.
    """
    if type(token_budget) is not int or token_budget < 1:
        raise ValueError("invalid chunk budget")
    parts = [turn["role"] + ": " + turn["content"] for turn in turns]
    text = "\n".join(parts)
    boundaries, cursor = [], 0
    for part in parts[:-1]:
        cursor += len(part)
        boundaries.append(cursor)
        cursor += 1
    pa = sum(ch.isascii() for ch in prefix)
    pn = len(prefix) - pa
    start = 0
    while start < len(text):
        a, n, end = pa, pn, start
        while end < len(text):
            ascii_char = text[end].isascii()
            na, nn = a + ascii_char, n + (not ascii_char)
            if (na + 3) // 4 + nn > token_budget:
                break
            a, n, end = na, nn, end + 1
        if end == start:
            raise ValueError("chunk prefix leaves no content room")
        if end < len(text):
            j = bisect_right(boundaries, end) - 1
            if j >= 0 and boundaries[j] > start:
                end = boundaries[j]
        yield prefix + text[start:end]
        start = end


def make_windows(record, *, window_mode="raw"):
    from .public_retrieval import blind_sessions
    from .reader_context import equal_budget_raw_chunks
    if window_mode not in WINDOW_MODES:
        raise ValueError("unknown window mode")
    windows = {}
    for session, raw in zip(blind_sessions(record), record["sessions"], strict=True):
        prefix = f"[{session.occurred_at}] "
        cursor = 0
        chunks = (turn_aligned_chunks(raw["turns"], prefix=prefix, token_budget=CHUNK_BUDGET)
                  if window_mode == "turn-aligned" else
                  equal_budget_raw_chunks(session.text, prefix=prefix, token_budget=CHUNK_BUDGET))
        for i, body in enumerate(chunks):
            wid = f"{session.source_id}-part-{i:04d}"
            if wid in windows:
                raise ValueError("duplicate window identity")
            windows[wid] = {"session_id": session.source_id, "text": body,
                            "occurred_at": session.occurred_at, "body_start": cursor,
                            "prefix_chars": len(prefix)}
            if not body.startswith(prefix) or body[len(prefix):] != session.text[cursor:cursor + len(body) - len(prefix)]:
                raise ValueError("window reconstruction mismatch")
            cursor += len(body) - len(prefix)
        if cursor != len(session.text):
            raise ValueError("incomplete window reconstruction")
    return windows


def bm25_arm(question, windows):
    from .public_retrieval import BlindSession, bm25
    from agent_memory.retrieval.packing import token_estimate
    started = perf_counter()
    pool = [BlindSession(wid, row["occurred_at"], row["text"]) for wid, row in windows.items()]
    ranked = bm25(question, pool, len(pool))
    items, used = [], 0
    for wid in ranked:
        body = windows[wid]["text"]
        cost = token_estimate(body)
        if used + cost > TOKEN_BUDGET:
            continue
        items.append({"text": body, "source_ids": [wid]})
        used += cost
        if len(items) == ITEM_LIMIT:
            break
    evidence = evidence_result(items, windows, token_estimate)
    return {**evidence, "ingest_seconds": 0.0,
            "retrieval_seconds": perf_counter() - started}


async def native_arm(question, windows, database, *, packing_version="v2"):
    from agent_memory.composition import build_local_kernel
    from agent_memory.domain import MemoryEvent, MemoryQuery, MemoryScope
    from agent_memory.retrieval.packing import token_estimate
    from .reader_context import core_reader_context
    scope = MemoryScope("public-development-retrieval", session_id="one-case")
    kernel = build_local_kernel(database, require_delivery_guard=True,
                                packing_version=packing_version)
    source_map = {}
    started = perf_counter()
    try:
        await kernel.initialize()
        for wid, row in windows.items():
            saved = await kernel.ingest_event(MemoryEvent(
                scope=scope, event_type="agent.memory", content=row["text"],
                # Each case has its own disposable database. Use neutral window
                # IDs rather than random UUIDs: native tie-breaks use identity.
                id=wid, occurred_at=datetime.fromisoformat(row["occurred_at"]),
                idempotency_key=wid))
            if saved.duplicate or saved.event_id != wid or saved.event_id in source_map or saved.claim_ids:
                raise ValueError("unexpected ingestion identity or extracted claims")
            source_map[saved.event_id] = wid
        ingest = perf_counter() - started
        started = perf_counter()
        bundle = await kernel.retrieve(MemoryQuery(scope, question, limit=ITEM_LIMIT,
            token_budget=TOKEN_BUDGET, include_current_state=False))
        # Validate the actual native citation proofs, not merely IDs from scores.
        context = core_reader_context(bundle, source_map, token_budget=TOKEN_BUDGET,
                                      item_limit=ITEM_LIMIT)
        evidence = evidence_result(context.delivered, windows, token_estimate)
        return {**evidence, "ingest_seconds": ingest,
                "retrieval_seconds": perf_counter() - started}
    finally:
        await kernel.close()


def pinned_inputs(prepared, *, score=False):
    from .public_retrieval import sha, DATASET_REVISION, DATASET_SHA256
    frozen = json.loads((ROOT / "protocol/manifest.json").read_text(encoding="utf-8"))
    manifest = json.loads((prepared / "manifest.json").read_text(encoding="utf-8"))
    if (manifest["dataset_revision"] != DATASET_REVISION or
            manifest["dataset_sha256"] != DATASET_SHA256):
        raise ValueError("dataset identity mismatch")
    names = ("development.case-ids.json", "gold.evaluator-only.jsonl") if score else (
        "development.case-ids.json", "corpus.jsonl", "queries.jsonl")
    for name in names:
        if not sha(prepared / name) == manifest["artifacts"][name] == frozen["artifacts"][name]:
            raise ValueError("frozen artifact mismatch: " + name)
    selected = json.loads((prepared / names[0]).read_text(encoding="utf-8"))
    if len(selected) != 50 or len(set(selected)) != 50:
        raise ValueError("not the frozen 50-case development set")
    return set(selected), sha(prepared / "manifest.json")


def read_selected(path, selected):
    found = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            key = row["case_id"]
            if key in selected:
                if key in found:
                    raise ValueError("duplicate case")
                found[key] = row
    if set(found) != selected:
        raise ValueError("incomplete cohort")
    return found


def write_new(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


async def retrieve(prepared, output, *, window_mode="raw"):
    if window_mode not in WINDOW_MODES:
        raise ValueError("unknown window mode")
    from .core import core_identity
    from .public_retrieval import sha, DATASET_REVISION, DATASET_SHA256
    selected, manifest_hash = pinned_inputs(prepared)
    queries = read_selected(prepared / "queries.jsonl", selected)
    corpus = read_selected(prepared / "corpus.jsonl", selected)
    identity = core_identity()
    if not identity["git_revision"]:
        raise ValueError("checkout commit required")
    if subprocess.check_output(["git", "diff", "--name-only", "HEAD", "--", "src", "experiments/public_longmemeval"],
                               text=True).strip():
        raise ValueError("tracked source modifications are not allowed")
    if output.exists():
        raise FileExistsError(output)
    rows = []
    with tempfile.TemporaryDirectory(prefix="public-native-retrieval-") as tmp:
        for index, cid in enumerate(sorted(selected)):
            query = queries[cid]
            if set(query) != {"case_id", "question", "question_date"}:
                raise ValueError("unexpected query fields")
            windows = make_windows(corpus.pop(cid), window_mode=window_mode)
            baseline = bm25_arm(query["question"], windows)
            native = await native_arm(query["question"], windows, Path(tmp) / f"case-{index}.sqlite3")
            for arm, row in zip(ARMS, (baseline, native), strict=True):
                rows.append({"case_id": cid, "arm": arm, **row})
            print(json.dumps({"completed_cases": index + 1}), flush=True)
    # No corpus text, question, answer, source body or original dataset ID in output.
    write_new(output, {"protocol": ALIGNED_PROTOCOL if window_mode == "turn-aligned" else PROTOCOL,
        "window_mode": window_mode, "dataset_revision": DATASET_REVISION,
        "dataset_sha256": DATASET_SHA256, "prepared_manifest_sha256": manifest_hash,
        "core_identity": identity, "runner_sha256": sha(Path(__file__)),
        "python": platform.python_version(), "platform": platform.platform(),
        "split": "development", "cases": len(selected), "item_limit": ITEM_LIMIT,
        "estimated_content_token_cap": TOKEN_BUDGET, "window_token_cap": CHUNK_BUDGET,
        "model_calls": 0, "model_tokens": 0, "model_api_cost_usd": 0,
        "rows": rows})


def percentile(values, q):
    return sorted(values)[max(0, math.ceil(len(values) * q) - 1)]


def score_rows(run, gold):
    from .public_retrieval import metrics
    window_mode_for_run(run)
    if (run["split"] != "development" or
            run["cases"] != len(gold) or run["item_limit"] != ITEM_LIMIT or
            run["estimated_content_token_cap"] != TOKEN_BUDGET or
            run["window_token_cap"] != CHUNK_BUDGET or
            any(run[key] != 0 for key in ("model_calls", "model_tokens", "model_api_cost_usd"))):
        raise ValueError("run protocol mismatch")
    expected = {(cid, arm) for cid in gold for arm in ARMS}
    seen = set()
    results, timing, tokens = defaultdict(list), defaultdict(list), defaultdict(list)
    strata = defaultdict(list)
    paired, case_totals = {}, {}
    for row in run["rows"]:
        cid, arm = row["case_id"], row["arm"]
        if (cid, arm) not in expected or (cid, arm) in seen:
            raise ValueError("unexpected or duplicate case/arm")
        seen.add((cid, arm))
        target = gold[cid]
        valid = {sid for group in target["original_source_map"].values() for sid in group}
        ranking = row["ranking"]
        total, covered = row["session_window_chars"], row["delivered_window_chars"]
        if (not set(total).issubset(valid) or set(total) != set(covered) or
                any(type(n) is not int or n <= 0 or type(covered[sid]) is not int or
                    not 0 <= covered[sid] <= n for sid, n in total.items()) or
                len(ranking) != len(set(ranking)) or len(ranking) > row["delivered_items"] or
                not set(ranking).issubset(valid) or set(ranking) != {sid for sid in covered if covered[sid]} or
                type(row["estimated_content_tokens"]) is not int or
                not 0 <= row["estimated_content_tokens"] <= TOKEN_BUDGET or
                type(row["delivered_items"]) is not int or not 0 <= row["delivered_items"] <= ITEM_LIMIT):
            raise ValueError("invalid delivered evidence record")
        if cid in case_totals and total != case_totals[cid]:
            raise ValueError("comparison window pools differ")
        case_totals[cid] = total
        elapsed = row["retrieval_seconds"]
        ingest = row["ingest_seconds"]
        if any(not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 for v in (elapsed, ingest)):
            raise ValueError("invalid latency")
        timing[arm].append((elapsed, ingest + elapsed))
        tokens[arm].append(row["estimated_content_tokens"])
        if target["abstention"]:
            continue
        relevant = set(target["answer_source_ids"])
        if not relevant or not relevant.issubset(valid) or not relevant.issubset(total):
            raise ValueError("invalid gold source identities")
        result = {key: value for k in (5, 10) for key, value in metrics(ranking, relevant, k).items()}
        result.update({f"session_recall@{k}": len(relevant.intersection(ranking[:k])) / len(relevant)
                       for k in (5, 10)})
        # Includes date prefixes repeated per raw window; not gold answer-span completeness.
        result["gold_session_window_char_fraction"] = sum(covered.get(sid, 0) for sid in relevant) / max(1, sum(total[sid] for sid in relevant))
        result["gold_sessions_fully_delivered"] = float(all(sid in total and covered[sid] == total[sid] for sid in relevant))
        results[arm].append(result)
        strata[(arm, target["question_type"])].append(result)
        paired[(cid, arm)] = result
    if seen != expected:
        raise ValueError("incomplete comparison; no aggregate emitted")
    def aggregate(rows):
        if not rows:
            raise ValueError("empty scored cohort")
        return {"scored": len(rows), **{key: sum(row[key] for row in rows) / len(rows) for key in rows[0]}}
    arms = {}
    for arm in ARMS:
        query_times, cold_times = zip(*timing[arm], strict=True)
        arms[arm] = {**aggregate(results[arm]), "abstention_not_scored": len(gold) - len(results[arm]),
            "query_p50_s": percentile(query_times, .5), "query_p95_s": percentile(query_times, .95),
            "ingest_plus_query_p50_s": percentile(cold_times, .5), "ingest_plus_query_p95_s": percentile(cold_times, .95),
            "mean_estimated_content_tokens": sum(tokens[arm]) / len(tokens[arm]),
            "by_type": {kind: aggregate(values) for (a, kind), values in strata.items() if a == arm}}
    return {"arms": arms, "paired_case_deltas": [{"case_id": cid,
        "delta": {key: paired[(cid, ARMS[1])][key] - paired[(cid, ARMS[0])][key]
                  for key in paired[(cid, ARMS[0])]}} for cid in sorted(gold)
        if not gold[cid]["abstention"]]}


def score(prepared, results, output, data):
    from .core import core_identity
    from .public_retrieval import sha, DATASET_REVISION, DATASET_SHA256
    selected, manifest_hash = pinned_inputs(prepared, score=True)
    run = json.loads(results.read_text(encoding="utf-8"))
    if (run["core_identity"] != core_identity() or
            run["prepared_manifest_sha256"] != manifest_hash or
            run["dataset_revision"] != DATASET_REVISION or run["dataset_sha256"] != DATASET_SHA256 or
            run["runner_sha256"] != sha(Path(__file__))):
        raise ValueError("run input identity mismatch")
    gold = read_selected(prepared / "gold.evaluator-only.jsonl", selected)
    if any(row["split"] != "development" for row in gold.values()):
        raise ValueError("holdout not eligible")
    from .answer_turn_coverage import score_answer_turns
    session_report = score_rows(run, gold)
    turn_report = score_answer_turns(data, selected, run, gold)
    write_new(output, {**{key: value for key, value in run.items() if key != "rows"},
        **session_report, "answer_turn_diagnostic": turn_report, "results_sha256": sha(results), "answer_accuracy": None,
        "official_score_equivalent": False, "limitations": [
            "Development only; no QA accuracy, abstention, Dense, or SOTA claim.",
            "Equal estimated evidence content and item caps, not equal tokenizer, work or monetary cost.",
            "BM25 builds term statistics during each query; native ingestion measured separately.",
            "Query latency includes evidence validation and coverage-record construction; not service-only latency.",
            "Gold session-window coverage includes repeated date prefixes; answer-turn diagnostic excludes them.",
            "Cross-window-mode comparisons use original session/turn metrics; repeated-prefix window totals differ. Compare latency only on the same runner.",
            "Answer-turn completeness measures labelled message content, not answer substrings or QA correctness; missing or unusable labels are reported separately.",
            "Official history preserved without question-date cutoff; no causal time-axis claim.",
            "Stable source IDs remove random identity tie-breaks; live ingestion and query clocks are not frozen.",
        ]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("retrieve", "score"):
        p = sub.add_parser(name)
        p.add_argument("--prepared", type=Path, required=True)
        p.add_argument("--output", type=Path, required=True)
        if name == "retrieve":
            p.add_argument("--window-mode", choices=WINDOW_MODES, default="raw")
        if name == "score":
            p.add_argument("--results", type=Path, required=True)
            p.add_argument("--data", type=Path, required=True,
                           help="Pinned raw dataset; evaluator only, never passed to retrieve")
    args = parser.parse_args()
    if args.command == "retrieve":
        asyncio.run(retrieve(args.prepared, args.output, window_mode=args.window_mode))
    else:
        score(args.prepared, args.results, args.output, args.data)


if __name__ == "__main__":
    main()
