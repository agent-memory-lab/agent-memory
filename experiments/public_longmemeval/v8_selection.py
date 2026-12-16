"""Freeze label-blind V8 development selections without a Reader or model."""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

from agent_memory.retrieval import analyzer
from agent_memory.retrieval.packing import token_estimate
from . import public_retrieval, v8_turn_order
from . import candidate_attribution as ca
from . import development_retrieval as dev
from .provider_contract import strict_json_loads
from .public_retrieval import BlindSession, DATASET_REVISION, DATASET_SHA256, bm25, sha
from .v8_preflight import MANIFEST_SHA256, PROTOCOL_DIR

# Independent reference: #47 candidate stages plus #48 Native and BM25
# deliveries. Preserve stage order, ignore timing and machine-specific fields.
CONTROL_SHA256 = "b3292fa469ec5ef632d577ad41d94a757ba7e2a424e2b8e9566b99dfef423441"
R11_V2_CONTROL_SHA256 = "a5f587fbfecfc2313e3d1cdc91782e5ff4dd75856a8304c3ce00b64a63f58e80"


def expected_control(profile=None):
    """Named, reviewed development pins only; no caller-supplied digest."""
    if profile is None:
        return CONTROL_SHA256
    if profile == "r11-v2":
        return R11_V2_CONTROL_SHA256
    raise ValueError("unknown control profile")


DELIVERY = ("ranking", "estimated_content_tokens", "delivered_items",
            "session_window_chars", "delivered_window_chars", "window_spans")


class ControlDrift(ValueError):
    """A rejected historical control; report contains hashes, never evidence text."""

    def __init__(self, report):
        self.report = report
        super().__init__("historical pool order, spans or controls changed: "
                         f"expected={report['expected']} actual={report['actual']} "
                         f"components={json.dumps(report['components'], sort_keys=True)}")


def controls(trace, matched, selected, manifest, *, control_profile=None):
    """Check the complete comparison before opening raw records or gold."""
    pin = expected_control(control_profile)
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
    if digest != pin:
        names = (*ca.STAGES[:-1], *dev.ARMS)
        parts = {name: sha256(json.dumps([[row[0], row[i]] for row in reference],
                     sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
                 for i, name in enumerate(names, 1)}
        # Only neutral development IDs and hashes; never accept a new control here.
        rows = {row[0]: {name: sha256(json.dumps([row[0], row[i]],
                sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
                for i, name in enumerate(names, 1)} for row in reference}
        raise ControlDrift(dict(schema="v8-rejected-control-drift/1",
                                split="development", retrieval_sha=trace["core_identity"]["git_revision"],
                                dataset_sha256=DATASET_SHA256, prepared_manifest_sha256=manifest,
                                expected=pin, actual=digest, components=parts,
                                rows=rows, quality_acceptance=False))
    return traced, paired


def eligible(windows, pool):
    if len(pool) > 60 or not pool.keys() <= windows.keys():
        raise ValueError("unexpected candidate pool")
    for wid, spans in pool.items():
        size = len(windows[wid]["text"])
        if (len(spans) != 1 or dev.merged_length(spans, size) != size
                or token_estimate(windows[wid]["text"]) > dev.CHUNK_BUDGET):
            raise ValueError("whole candidate windows required")


def han_matches(question, turns, ascii_hits):
    """Preserve the first ASCII hit and add at most two distinct Han matches."""
    terms = frozenset(t for t in analyzer.lexical_terms(question) if not t.isascii())
    if not terms:
        return ascii_hits
    ranked = bm25(question, turns, len(turns), tokenizer=analyzer.lexical_terms)
    bodies = {turn.source_id: turn.text for turn in turns}
    # A question echo can match every term while a shorter reply supplies
    # the fact. Keep different match sets. Repeats still compete by pool rank.
    promoted, seen = [], set()
    for key in ranked:
        matched = terms.intersection(analyzer.lexical_terms(bodies[key]))
        if matched and matched not in seen:
            promoted.append(key)
            seen.add(matched)
            if len(promoted) == 2:
                break
    return ascii_hits[:1] + promoted + ascii_hits[1:]


def select(question, sessions, windows, pool, native, *, han_turns=False, ordered_turns=False, prefix_fill=False):
    """Interleave RRF with lexical turn matches. Also test protecting Native spans.

    Reconstruct role boundaries from the structured blind transcript, never from
    speaker-like strings in message text. Score only content inside the pool.
    """
    if any(type(flag) is not bool for flag in (han_turns, ordered_turns, prefix_fill)):
        raise ValueError("invalid selection mode")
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

    user_ends = {}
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
                    # Prefixes retain timestamps, role markers and every user
                    # fragment. Boundaries come from roles, never in-band text.
                    user_ends[wid] = prefix + hi
                # Preserve the exact Native excerpt if it already contains this
                # entire piece. A turn crossing windows needs every such piece.
                if wid in native:
                    a, b = native[wid][0]
                    if a <= prefix + lo and prefix + hi <= b:
                        protected[wid] = [a, b]

    def pack(hits, keep=None, *, upgrade=False, prefixes=False):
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
            end = user_ends.get(wid, len(text)) if prefixes else len(text)
            cost = token_estimate(text[:end])
            if wid in chosen:
                a, b = chosen[wid]
                cost -= token_estimate(text[a:b])
            elif len(chosen) == dev.ITEM_LIMIT:
                continue
            if used + cost <= dev.TOKEN_BUDGET:
                chosen[wid] = [0, end]
                used += cost
        if prefixes:
            # Restore trailing replies in original priority order whenever
            # they fit. Never synthesize or reorder text within a window.
            for wid, (_, end) in chosen.items():
                text = windows[wid]["text"]
                delta = token_estimate(text) - token_estimate(text[:end])
                if used + delta <= dev.TOKEN_BUDGET:
                    chosen[wid] = [0, len(text)]
                    used += delta
        return [[wid, a, b] for wid, (a, b) in chosen.items()]

    hits = bm25(question, turns, len(turns))
    excerpts = {k: span for k, span in protected.items() if span != [0, len(windows[k]["text"])]}
    arms = {"rank": pack([]), "turn": pack(hits), "user_turn": pack(bm25(question, users, len(users))),
            "guarded": pack(hits, protected), "excerpts": pack(hits, excerpts, upgrade=True)}
    if prefix_fill:
        anchors = {wid: [0, user_ends.get(wid, end)] for wid, _, end in arms["turn"]}
        arms["turn_refill"] = pack(hits, anchors, prefixes=True)
        arms["turn_prefix"] = pack(hits, prefixes=True)
    if han_turns:
        arms["turn_han"] = pack(han_matches(question, turns, hits))
    if ordered_turns:
        bodies = {sid: [(a, b) for a, b, _ in entries if a < b] for sid, entries in ranges.items()}
        base = arms["turn"]
        arms["turn_ordered"] = v8_turn_order.restore_order(base, windows, bodies)
        if han_turns:
            # A lexical hit can repeat the question. Preserve baseline priority
            # among retained windows, then append replacements before grouping.
            promoted = arms["turn_han"]
            stable = [row for row in base if row in promoted] + [row for row in promoted if row not in base]
            arms["turn_han_ordered"] = v8_turn_order.restore_order(stable, windows, bodies)
    return arms


def read_artifact(path):
    raw = path.read_bytes()
    return strict_json_loads(raw), sha256(raw).hexdigest()


def freeze(prepared, candidates, matched, *, han_turns=False, ordered_turns=False):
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
                           stages["reranked_exact"], stages["delivered_exact"],
                           han_turns=han_turns, ordered_turns=ordered_turns)
    frozen = dict(schema="v8-blind-selection/1", retrieval_sha=trace["core_identity"]["git_revision"],
                  selector_sha256=sha(Path(__file__)), candidate_sha256=candidate_hash,
                  matched_sha256=matched_hash, control_sha256=CONTROL_SHA256,
                  prepared_manifest_sha256=manifest, rows=rows)
    pin_options(frozen, han_turns, ordered_turns, schema="v8-blind-turn-delivery/1")
    return frozen, traced, paired


def pin_options(frozen, han_turns, ordered_turns, *, schema):
    """Bind optional selectors to their code and analyzer revision."""
    if han_turns or ordered_turns:
        frozen.update(schema=schema, han_turns=han_turns, ordered_turns=ordered_turns,
                      bm25_sha256=sha(public_retrieval.__file__))
        if han_turns:
            frozen.update(analyzer_version=analyzer.LEXICAL_ANALYZER_VERSION,
                          analyzer_sha256=sha(analyzer.__file__))
        if ordered_turns:
            frozen["ordering_sha256"] = sha(v8_turn_order.__file__)


def add_turn_options(parser):
    parser.add_argument("--han-turns", action="store_true", help="Add Han-aware turn matching")
    parser.add_argument("--ordered-turns", action="store_true", help="Group complete turns in source order")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("prepared", "candidates", "matched", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    add_turn_options(parser)
    args = parser.parse_args()
    frozen, _, _ = freeze(args.prepared, args.candidates, args.matched,
                          han_turns=args.han_turns, ordered_turns=args.ordered_turns)
    dev.write_new(args.output, frozen)
