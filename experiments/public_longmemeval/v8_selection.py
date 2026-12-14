"""Freeze label-blind V8 development selections without a Reader or model."""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

from agent_memory.retrieval.packing import token_estimate
from . import candidate_attribution as ca
from . import development_retrieval as dev
from .public_retrieval import BlindSession, DATASET_REVISION, DATASET_SHA256, bm25, sha
from .v8_preflight import MANIFEST_SHA256, PROTOCOL_DIR

# Independent reference: #47 candidate stages plus #48 Native and BM25
# deliveries. Preserve stage order, ignore timing and machine-specific fields.
CONTROL_SHA256 = "b3292fa469ec5ef632d577ad41d94a757ba7e2a424e2b8e9566b99dfef423441"
DELIVERY = ("ranking", "estimated_content_tokens", "delivered_items",
            "session_window_chars", "delivered_window_chars", "window_spans")


def controls(trace, matched, selected, manifest):
    """Check the complete comparison before opening raw records or gold."""
    expected = dict(split="development", window_mode="turn-aligned", cases=50,
                    prepared_manifest_sha256=manifest, dataset_revision=DATASET_REVISION,
                    dataset_sha256=DATASET_SHA256, estimated_content_token_cap=dev.TOKEN_BUDGET,
                    item_limit=dev.ITEM_LIMIT, window_token_cap=dev.CHUNK_BUDGET,
                    model_calls=0, model_tokens=0, model_api_cost_usd=0)
    for run, protocol in ((trace, ca.PROTOCOL), (matched, dev.ALIGNED_PROTOCOL)):
        if run["protocol"] != protocol or any(run[k] != v for k, v in expected.items()):
            raise ValueError("protocol mismatch")
    if not trace["core_identity"]["git_revision"] or trace["core_identity"] != matched["core_identity"]:
        raise ValueError("different retrieval revisions")
    traced = {r["case_id"]: r for r in trace["rows"]}
    paired = {(r["case_id"], r["arm"]): r for r in matched["rows"]}
    if (len(trace["rows"]) != len(traced) or traced.keys() != selected
            or len(matched["rows"]) != len(paired)
            or paired.keys() != {(cid, arm) for cid in selected for arm in dev.ARMS}):
        raise ValueError("incomplete or duplicate development controls")
    reference = []
    for cid in sorted(selected):
        row = traced[cid]
        stages = row["stages"]
        arms = [{k: paired[cid, arm][k] for k in DELIVERY} for arm in dev.ARMS]
        if (row["delivery"] != arms[1] or stages["delivered_exact"] != arms[1]["window_spans"]
                or set(stages) != set(ca.STAGES)):
            raise ValueError("instrumentation changed native delivery")
        reference.append([cid, *[list(stages[s].items()) for s in ca.STAGES[:-1]], *arms])
    digest = sha256(json.dumps(reference, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if digest != CONTROL_SHA256:
        raise ValueError("historical pool order, spans or controls changed")
    return traced, paired


def eligible(windows, pool):
    if len(pool) > 60 or not pool.keys() <= windows.keys():
        raise ValueError("unexpected candidate pool")
    for wid, spans in pool.items():
        size = len(windows[wid]["text"])
        if (len(spans) != 1 or dev.merged_length(spans, size) != size
                or token_estimate(windows[wid]["text"]) > dev.CHUNK_BUDGET):
            raise ValueError("whole candidate windows required")


def select(question, sessions, windows, pool, native):
    """Interleave RRF with lexical turn matches. Also test protecting Native spans.

    Reconstruct role boundaries from the structured blind transcript, never from
    speaker-like strings in message text. Score only content inside the pool.
    """
    eligible(windows, pool)
    if not native.keys() <= pool.keys() or any(len(spans) != 1 for spans in native.values()):
        raise ValueError("expected one native span per delivered candidate")
    ranges = defaultdict(list)
    for session in sessions:
        offset = 0
        for t in session["turns"]:
            start = offset + len(t["role"]) + 2
            end = start + len(t["content"])
            ranges[session["source_id"]].append((start, end, t["role"]))
            offset = end + 1

    turns, users, parent, protected = [], [], {}, {}
    for wid in pool:
        w = windows[wid]
        offset = w["body_start"]
        prefix = w["prefix_chars"]
        body = w["text"][prefix:]
        if wid in native:
            dev.merged_length(native[wid], len(w["text"]))
        for start, end, role in ranges[w["session_id"]]:
            lo, hi = max(0, start - offset), min(len(body), end - offset)
            if lo < hi:
                key = f"turn-{len(turns):06d}"
                parent[key] = wid
                turns.append(BlindSession(key, w["occurred_at"], body[lo:hi]))
                if role == "user":
                    users.append(turns[-1])
                # Preserve the exact Native excerpt if it already contains this
                # entire piece. A turn crossing windows needs every such piece.
                if wid in native:
                    a, b = native[wid][0]
                    if a <= prefix + lo and prefix + hi <= b:
                        protected[wid] = [a, b]

    def pack(hits, keep=None, *, upgrade=False):
        extra = iter(dict.fromkeys(parent[t] for t in hits))
        primary = iter(pool)
        chosen = dict(keep or {})
        used = sum(token_estimate(windows[k]["text"][a:b]) for k, (a, b) in chosen.items())
        if used > dev.TOKEN_BUDGET or len(chosen) > dev.ITEM_LIMIT:
            raise ValueError("native reservation exceeds budget")
        # In the excerpt arm, revisit reservations in rank order and charge
        # only the additional cost of replacing a slice with its whole window.
        seen = set() if upgrade else set(chosen)
        for i in range(len(pool) - len(seen)):
            first, second = (primary, extra) if i % 2 == 0 else (extra, primary)
            wid = next(k for lane in (first, second) for k in lane if k not in seen)
            seen.add(wid)
            text = windows[wid]["text"]
            cost = token_estimate(text)
            if wid in chosen:
                a, b = chosen[wid]
                cost -= token_estimate(text[a:b])
            elif len(chosen) == dev.ITEM_LIMIT:
                continue
            if used + cost <= dev.TOKEN_BUDGET:
                chosen[wid] = [0, len(text)]
                used += cost
        return [[wid, a, b] for wid, (a, b) in chosen.items()]

    hits = bm25(question, turns, len(turns))
    excerpts = {k: span for k, span in protected.items() if span != [0, len(windows[k]["text"])]}
    return {"rank": pack([]), "turn": pack(hits), "user_turn": pack(bm25(question, users, len(users))),
            "guarded": pack(hits, protected), "excerpts": pack(hits, excerpts, upgrade=True)}


def read_artifact(path):
    raw = path.read_bytes()
    return json.loads(raw), sha256(raw).hexdigest()


def freeze(prepared, candidates, matched):
    # Only neutral case IDs and blind files are needed here. Even the original
    # question IDs (which encode abstention) stay out of this process.
    if sha(PROTOCOL_DIR / "manifest.json") != MANIFEST_SHA256:
        raise ValueError("protocol digest mismatch")
    selected, manifest = dev.pinned_inputs(prepared)
    trace, candidate_hash = read_artifact(candidates)
    run, matched_hash = read_artifact(matched)
    traced, paired = controls(trace, run, selected, manifest)
    if trace["runner_sha256"] != sha(Path(ca.__file__)) or run["runner_sha256"] != sha(Path(dev.__file__)):
        raise ValueError("retrieval runner changed")
    queries = dev.read_selected(prepared / "queries.jsonl", selected)
    records = dev.read_selected(prepared / "corpus.jsonl", selected)
    rows = {}
    for cid in sorted(selected):
        if set(queries[cid]) != {"case_id", "question", "question_date"}:
            raise ValueError("unexpected query fields")
        record = records.pop(cid)
        windows = dev.make_windows(record, window_mode="turn-aligned")
        stages = traced[cid]["stages"]
        rows[cid] = select(queries[cid]["question"], record["sessions"], windows,
                           stages["reranked_exact"], stages["delivered_exact"])
    frozen = dict(schema="v8-blind-selection/1", retrieval_sha=trace["core_identity"]["git_revision"],
                  selector_sha256=sha(Path(__file__)), candidate_sha256=candidate_hash,
                  matched_sha256=matched_hash, control_sha256=CONTROL_SHA256,
                  prepared_manifest_sha256=manifest, rows=rows)
    return frozen, traced, paired


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("prepared", "candidates", "matched", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    frozen, _, _ = freeze(args.prepared, args.candidates, args.matched)
    dev.write_new(args.output, frozen)
