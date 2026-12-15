"""V8-28 blind, per-case retrieval ablation. Only frozen vector lookups are needed."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from agent_memory.retrieval.evidence_research_adapters import _vector
from agent_memory.retrieval.model_contracts import digest
from agent_memory.retrieval.packing import token_estimate
from agent_memory.retrieval.semantic import SemanticVectorSpec
from agent_memory.retrieval.source_embeddings import EmbeddingResponse

from . import development_retrieval as dev
from .public_retrieval import BlindSession, bm25, sha
from .reader_context import equal_evidence_context
from .v8_preflight import MANIFEST_SHA256, PROTOCOL_DIR, _pinned_json

TOP_K = 60
RRF_K = 60
PROTOCOL = "v8-blind-window-retrieval/1"


@dataclass(frozen=True, slots=True)
class VectorInput:
    space_id: str
    case_id: str
    role: str
    source_id: str
    text: str

    @property
    def key(self):
        return digest(asdict(self))


def _unit(request, lookup, dimension):
    try:
        result = lookup(request)
    except Exception:
        raise ValueError(f"{request.role} vector lookup failed") from None
    if (type(result) is not EmbeddingResponse or result.configuration_sha256 != request.space_id
            or result.input_sha256 != request.key):
        raise ValueError(f"{request.role} vector identity mismatch")
    # Reuse the native offline route's finite, bounded and overflow-safe cosine math.
    unit = _vector(result.values, dimension)
    if not any(unit):
        raise ValueError("zero vector has no cosine")
    return unit


def _date(value):
    if not isinstance(value, str) or len(value) > 64:
        return False
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


def _windows(record, query, dimension):
    if (set(query) != {"case_id", "question", "question_date"}
            or set(record) != {"case_id", "sessions"} or record["case_id"] != query["case_id"]
            or not isinstance(query["question"], str) or not query["question"].strip()
            or len(query["question"]) > 4096 or not _date(query["question_date"])
            or type(record["sessions"]) is not list or len(record["sessions"]) > 4096):
        raise ValueError("invalid blind pair")
    if query["case_id"] != "synthetic":
        pins = _pinned_json(PROTOCOL_DIR / "manifest.json", MANIFEST_SHA256)["artifacts"]
        name = "development.case-ids.json"
        if query["case_id"] not in _pinned_json(PROTOCOL_DIR / name, pins[name]):
            raise ValueError("not a development case")
    ids, chars = set(), 0
    for session in record["sessions"]:
        if type(session) is not dict or set(session) != {"source_id", "occurred_at", "turns"}:
            raise ValueError("invalid blind source")
        sid = session.get("source_id")
        if (not isinstance(sid, str) or not re.fullmatch(r"session-[0-9]{4}", sid) or sid in ids
                or not _date(session.get("occurred_at")) or type(session.get("turns")) is not list):
            raise ValueError("invalid blind source")
        ids.add(sid)
        for t in session["turns"]:
            if (type(t) is not dict or set(t) != {"role", "content"}
                    or t["role"] not in ("assistant", "user") or type(t["content"]) is not str):
                raise ValueError("invalid blind turn")
            chars += len(t["content"]) + len(t["role"]) + 2
            if chars > 4096 * dev.CHUNK_BUDGET * 4:
                raise ValueError("window text budget exceeded")
    windows = dev.make_windows(record, window_mode="turn-aligned")
    if not 0 < len(windows) <= 4096 or len(windows) * dimension > 1_048_576:
        raise ValueError("window vector budget exceeded")
    return windows


def _fusion(lexical, dense, weight):
    scores = {}
    for lane, fraction in ((lexical, 1 - weight), (dense, weight)):
        for rank, wid in enumerate(lane, 1):
            scores[wid] = scores.get(wid, 0.0) + fraction / (RRF_K + rank)
    return sorted(scores, key=lambda wid: (-scores[wid], wid))[:TOP_K]


def compare(record, query, *, spec, query_lookup, document_lookup, dense_weight=0.5):
    """Return a text-free trace and transient ReaderContexts from one blind projection.

    The host supplies frozen lookup functions. Each takes a VectorInput and returns
    an EmbeddingResponse bound to its space_id and key. No retry or silent fallback.
    """
    if (type(spec) is not SemanticVectorSpec or type(dense_weight) not in (int, float)
            or not 0 < dense_weight < 1):
        raise ValueError("invalid vector space or fusion weight")
    windows = _windows(record, query, spec.dimension)
    question, cid = query["question"], query["case_id"]
    pair_id, space = digest([query, record]), digest(asdict(spec))
    pool = [BlindSession(wid, row["occurred_at"], row["text"]) for wid, row in windows.items()]
    lexical = bm25(question, pool, TOP_K)
    request = VectorInput(space, cid, "query", "", question)
    q = _unit(request, query_lookup, spec.dimension)
    scores = {}
    for doc in pool:
        source = VectorInput(space, cid, "document", doc.source_id, doc.text)
        unit = _unit(source, document_lookup, spec.dimension)
        scores[doc.source_id] = math.fsum(a * b for a, b in zip(q, unit, strict=True))
    # A stable sort keeps the lexical order on cosine ties. Reranking cannot
    # introduce windows. Independent retrieval inspects every authorized window.
    reranked = sorted(lexical, key=lambda wid: -scores[wid])
    dense = sorted((wid for wid in scores if scores[wid] > 0),
                   key=lambda wid: (-scores[wid], wid))[:TOP_K]
    lanes = {"bm25": lexical, "rerank": reranked, "dense": dense,
             "fusion": _fusion(lexical, dense, dense_weight)}
    arms, contexts = {}, {}
    for arm, ranking in lanes.items():
        items = [{"id": wid, "text": windows[wid]["text"], "source_ids": [wid]} for wid in ranking]
        packed = equal_evidence_context(items, token_budget=dev.TOKEN_BUDGET, item_limit=dev.ITEM_LIMIT)
        contexts[arm] = packed
        evidence = dev.evidence_result(packed.delivered, windows, token_estimate)
        arms[arm] = dict(evidence, candidate_ids=ranking,
                         reader_sha256=sha256(packed.context.encode()).hexdigest())
    baseline = arms["bm25"]["window_spans"]
    for arm in arms.values():
        delivered = arm["window_spans"]
        arm["added_windows"] = [wid for wid in delivered if wid not in baseline]
        arm["displaced_windows"] = [wid for wid in baseline if wid not in delivered]
    return dict(protocol=PROTOCOL, case_id=cid, pair_sha256=pair_id, runner_sha256=sha(Path(__file__)),
                space_id=space, scores_sha256=digest(scores), vector_count=len(pool) + 1,
                window_mode="turn-aligned", candidate_limit=TOP_K, rrf_k=RRF_K,
                dense_weight=dense_weight, item_limit=dev.ITEM_LIMIT,
                estimated_content_token_cap=dev.TOKEN_BUDGET, window_token_cap=dev.CHUNK_BUDGET,
                official_score_equivalent=False, arms=arms), contexts


def example():
    """Ten lexical distractors and a paraphrase outside the lexical pool."""
    date = "2026-01-01T00:00:00+00:00"
    texts = ["My automobile is navy."] + ["A car manual."] * 10
    sessions = [dict(source_id=f"session-{i:04d}", occurred_at=date,
                     turns=[dict(role="user", content=body)]) for i, body in enumerate(texts)]
    record = dict(case_id="synthetic", sessions=sessions)
    query = dict(case_id="synthetic", question="car color", question_date=date)
    spec = SemanticVectorSpec("fixture", "two-axis", 2, "l2", "synthetic/1")

    def lookup(req):
        values = (1, 0) if req.role == "query" or "automobile" in req.text else (0, 1)
        return EmbeddingResponse(req.space_id, req.key, values)

    return compare(record, query, spec=spec, query_lookup=lookup, document_lookup=lookup)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the synthetic, model-free V8-28 example.")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    trace, _ = example()
    if args.output:
        dev.write_new(args.output, trace)
    else:
        print(json.dumps(trace, indent=2))
