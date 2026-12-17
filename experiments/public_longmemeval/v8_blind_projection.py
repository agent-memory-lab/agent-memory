"""Read a custodian-pinned development-only blind bundle, never the full dataset.

The caller must mount only the blind bundle. A trusted manifest digest attests
its derivation; this reader cannot prove provenance from a self-issued digest.
"""
from hashlib import sha256
import json
from pathlib import Path
import re

DATASET_SHA256 = "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442"
DEVELOPMENT_IDS_SHA256 = "d2c0f15a9381d65109e52aae871adc518b48e5e3dddec0e972a56881f3245107"
SOURCE_ARTIFACTS = {
    "corpus.jsonl": "082290d41f9618bb029573eecbe7d30c744b698835fbe717f762d70c0762baeb",
    "queries.jsonl": "86e692380528865f7e2c130b9f9e1151d8ca39a932e9f91adff31458166c1093",
}
FILES = {"manifest.json", "development.case-ids.json", *SOURCE_ARTIFACTS}


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _json(raw):
    return json.loads(raw, object_pairs_hook=_unique)


def _read(path, expected):
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("missing trusted digest")
    if path.is_symlink() or not path.is_file():
        raise ValueError("not a regular bundle file")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError("bundle digest mismatch")
    return raw


def _rows(raw, selected, fields):
    result = {}
    for line in raw.splitlines():
        row = _json(line)
        if not isinstance(row, dict) or set(row) != fields:
            raise ValueError("unexpected blind row metadata")
        cid = row["case_id"]
        if not isinstance(cid, str) or cid not in selected or cid in result:
            raise ValueError("foreign or duplicate case")
        result[cid] = row
    if result.keys() != selected:
        raise ValueError("incomplete development cohort")
    return result


def load_blind_projection(root: Path, *, manifest_sha256: str):
    """Return (manifest, queries, corpus) from exactly the pinned 50 blind cases.

    The digest must come from an authorized custodian outside the selector.
    Every parsed byte comes from the same read that was hashed. This is not an
    OS sandbox or a replacement for isolation of the custodian and evaluator.
    """
    if root.is_symlink() or {p.name for p in root.iterdir()} != FILES:
        raise ValueError("unexpected blind bundle contents")
    manifest = _json(_read(root / "manifest.json", manifest_sha256))
    if (set(manifest) != {"schema", "dataset_sha256", "prepared_manifest_sha256",
                          "source_artifacts", "artifacts"}
            or manifest["schema"] != "v8-development-blind/1"
            or manifest["dataset_sha256"] != DATASET_SHA256
            or manifest["source_artifacts"] != SOURCE_ARTIFACTS
            or not isinstance(manifest["prepared_manifest_sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", manifest["prepared_manifest_sha256"])
            or set(manifest["artifacts"]) != FILES - {"manifest.json"}
            or manifest["artifacts"]["development.case-ids.json"] != DEVELOPMENT_IDS_SHA256):
        raise ValueError("projection lineage mismatch")
    ids = _json(_read(root / "development.case-ids.json", DEVELOPMENT_IDS_SHA256))
    if (not isinstance(ids, list) or len(ids) != 50
            or any(not isinstance(cid, str) or not re.fullmatch(r"case-[0-9a-f]{24}", cid) for cid in ids)
            or len(set(ids)) != 50):
        raise ValueError("not the frozen development cohort")
    selected = set(ids)
    queries = _rows(_read(root / "queries.jsonl", manifest["artifacts"]["queries.jsonl"]),
                    selected, {"case_id", "question", "question_date"})
    corpus = _rows(_read(root / "corpus.jsonl", manifest["artifacts"]["corpus.jsonl"]),
                   selected, {"case_id", "sessions"})
    for query in queries.values():
        if any(not isinstance(query[k], str) for k in ("question", "question_date")):
            raise ValueError("invalid query")
    for record in corpus.values():
        if not isinstance(record["sessions"], list):
            raise ValueError("invalid sessions")
        seen = set()
        for session in record["sessions"]:
            if (not isinstance(session, dict) or set(session) != {"source_id", "occurred_at", "turns"}
                    or not isinstance(session["source_id"], str)
                    or not re.fullmatch(r"session-[0-9]{4,}", session["source_id"])
                    or session["source_id"] in seen or not isinstance(session["occurred_at"], str)
                    or not isinstance(session["turns"], list)):
                raise ValueError("invalid blind session")
            seen.add(session["source_id"])
            for turn in session["turns"]:
                if (not isinstance(turn, dict) or set(turn) != {"role", "content"}
                        or turn["role"] not in ("user", "assistant") or not isinstance(turn["content"], str)):
                    raise ValueError("invalid blind turn")
    return manifest, queries, corpus
