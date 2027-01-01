"""Pinned, model-free development replay. Use only the isolated workflow checkout.

Project and score each consume and remove one disposable verified download.
No full dataset or evaluator projection is present when selections are frozen.
"""
import argparse
import asyncio
from collections import defaultdict
import hmac
import json
from pathlib import Path
import re
import secrets
import tempfile

from . import candidate_attribution as ca, development_retrieval as dev
from . import public_retrieval as public, v8_blind_projection as blind
from . import v8_projected_selection as projected
from .core import core_identity
from .v8_preflight import MANIFEST_SHA256, PROTOCOL_DIR
from .v8_selection import ControlDrift, expected_control

SOURCE = "source.tmp"
IDS = "development.case-ids.json"
OPTIONS = dict(prefix_fill=True, turn_groups=True, han_turns=True, ordered_turns=True, replace_turns=True)
ARMS = {"turn_refill", "turn_prefix", "rank", "turn", "user_turn", "guarded", "excerpts", "turn_han", "turn_ordered",
        "turn_han_ordered", "complete_turn", "complete_turn_first", "turn_replace", "turn_replace_guarded"}


def selected_records(raw, ids):
    """Skip unselected objects, decoding only top-level IDs and selected records."""
    found = set()
    depth = 0
    # Quoted content (including braces, escapes and embedded JSON) is one token.
    tokens = re.finditer(rb'"(?:[^"\\]++|\\.)*+"|[{}]', raw)
    for token in tokens:
        start = token.start()
        char = raw[start]
        if char == 123:
            if not depth:
                offset, cid = start, None
            depth += 1
        elif char == 125:
            depth -= 1
            if depth == 0 and cid in ids:
                if cid in found:
                    raise ValueError("duplicate development record")
                row = json.loads(raw[offset:token.end()])
                if cid != "case-" + public.stable(row["question_id"])[:24]:
                    raise ValueError("development case mismatch")
                found.add(cid)
                yield cid, row
        elif (depth == 1 and token.end() - start == 13 and token.group() == b'"question_id"'
              and re.match(rb'\s*:', raw[token.end():token.end()+32])):
            cid = "case-" + public.stable(json.loads(next(tokens).group()))[:24]
    if depth or found != ids:
        raise ValueError("incomplete development records")


def records(root):
    source = root / SOURCE
    if public.sha(PROTOCOL_DIR / "manifest.json") != MANIFEST_SHA256:
        raise ValueError("protocol changed")
    ids = set(json.loads(blind._read(PROTOCOL_DIR / IDS, blind.DEVELOPMENT_IDS_SHA256)))
    if len(ids) != 50 or public.sha(source) != public.DATASET_SHA256:
        raise ValueError("unverified dataset or development IDs")
    raw = source.read_bytes()
    source.unlink()
    return selected_records(raw, ids)


def project(root):
    target = root / "blind"
    target.mkdir(parents=True)
    (target / IDS).write_bytes((PROTOCOL_DIR / IDS).read_bytes())
    with (target / "corpus.jsonl").open("x", encoding="utf-8") as corpus, (
        target / "queries.jsonl").open("x", encoding="utf-8") as queries:
        for cid, row in records(root):
            sessions = []
            for i, (date, turns) in enumerate(zip(row["haystack_dates"], row["haystack_sessions"], strict=True)):
                sessions.append(dict(source_id=f"session-{i:04d}", occurred_at=public.timestamp(date),
                                     turns=[dict(role=t["role"], content=t["content"]) for t in turns
                                            if t["role"] in {"user", "assistant"}]))
            sessions.sort(key=lambda s: (s["occurred_at"], s["source_id"]))
            print(json.dumps(dict(case_id=cid, sessions=sessions), ensure_ascii=False), file=corpus)
            print(json.dumps(dict(case_id=cid, question=row["question"],
                                  question_date=public.timestamp(row["question_date"]))), file=queries)
    dev.write_new(target / "manifest.json", dict(
        schema="v8-development-blind/1", dataset_sha256=public.DATASET_SHA256,
        prepared_manifest_sha256=MANIFEST_SHA256, source_artifacts=blind.SOURCE_ARTIFACTS,
        artifacts={p.name: public.sha(p) for p in target.iterdir()}))
    (root / "blind.sha256").write_text(public.sha(target / "manifest.json"), encoding="ascii")


async def freeze(root, *, control_profile=None):
    expected_control(control_profile)
    if (root / SOURCE).exists() or (root / "scoring.json").exists():
        raise ValueError("blind workspace contains non-blind inputs")
    digest = (root / "blind.sha256").read_text(encoding="ascii")
    manifest, queries, corpus = blind.load_blind_projection(root / "blind", manifest_sha256=digest)
    identity = core_identity()
    common = dict(split="development", cases=len(queries), window_mode="turn-aligned",
                  dataset_revision=public.DATASET_REVISION, dataset_sha256=public.DATASET_SHA256,
                  prepared_manifest_sha256=manifest["prepared_manifest_sha256"], core_identity=identity,
                  item_limit=dev.ITEM_LIMIT, estimated_content_token_cap=dev.TOKEN_BUDGET,
                  window_token_cap=dev.CHUNK_BUDGET, model_calls=0, model_tokens=0, model_api_cost_usd=0)
    controls, traces = [], []
    for i, cid in enumerate(sorted(queries), 1):
        question = queries[cid]["question"]
        windows = dev.make_windows(corpus.pop(cid), window_mode="turn-aligned")
        with tempfile.TemporaryDirectory() as tmp:
            native = await dev.native_arm(question, windows, Path(tmp) / "native.db")
            trace = await ca.retrieve_case(question, windows, Path(tmp) / "trace.db")
        for name, row in zip(dev.ARMS, (dev.bm25_arm(question, windows), native), strict=True):
            controls.append(dict(case_id=cid, arm=name, **row))
        traces.append(dict(case_id=cid, **trace))
        print(f"Completed {i} development cases", flush=True)
    candidates, matched = root / "candidates.json", root / "matched.json"
    dev.write_new(candidates, dict(common, protocol=ca.PROTOCOL, runner_sha256=public.sha(ca.__file__), rows=traces))
    dev.write_new(matched, dict(common, protocol=dev.ALIGNED_PROTOCOL, runner_sha256=public.sha(dev.__file__), rows=controls))
    try:
        frozen, _, _ = projected.freeze_projected(root / "blind", candidates, matched,
                                                   manifest_sha256=digest, control_profile=control_profile, **OPTIONS)
    except ControlDrift as error:
        dev.write_new(root / "control-drift.json", error.report)
        raise
    if any(set(row) != ARMS for row in frozen["rows"].values()):
        raise ValueError("missing or unexpected ablation arms")
    dev.write_new(root / "selected.json", frozen)


def scoring_rows(selected):
    from .answer_turn_coverage import labelled_turn_ranges

    key = secrets.token_bytes(32)
    rows = []
    for cid, row in selected:
        source_map = defaultdict(list)
        for index, sid in enumerate(row["haystack_session_ids"]):
            source_map[sid].append(f"session-{index:04d}")
        original = sorted(set(row["answer_session_ids"]))
        if any(len(source_map[sid]) != 1 for sid in original):
            raise ValueError("ambiguous source")
        labels, unusable = labelled_turn_ranges(row)
        rows.append(dict(case_id=cid, question_type=row["question_type"],
                         abstention="_abs" in row["question_id"], unusable=unusable, turns=labels,
                         answer_source_ids=[source_map[sid][0] for sid in original],
                         source_clusters=["cluster-" + hmac.digest(key, sid.encode(), "sha256").hex()
                                          for sid in original]))
    return rows


def score(root, *, control_profile=None):
    from .v8_projected_oracle import audit_projected
    from .v8_loss_report import diagnose, reclassify_selection_only

    digest = (root / "blind.sha256").read_text(encoding="ascii")
    labels = root / "scoring.json"
    selected = root / "selected.json"
    if not selected.is_file():
        raise ValueError("missing frozen selections")
    frozen = json.loads(selected.read_bytes())
    if (frozen.get("control_profile") != control_profile
            or frozen.get("control_sha256") != expected_control(control_profile)):
        raise ValueError("frozen control profile mismatch")
    dev.write_new(labels, dict(schema="v8-development-scoring/1", dataset_sha256=public.DATASET_SHA256,
                              development_ids_sha256=blind.DEVELOPMENT_IDS_SHA256, blind_manifest_sha256=digest,
                              prepared_manifest_sha256=MANIFEST_SHA256, rows=scoring_rows(records(root))))
    report = audit_projected(root / "blind", root / "candidates.json", root / "matched.json",
                             root / "selected.json", labels, manifest_sha256=digest,
                             scoring_sha256=public.sha(labels), control_profile=control_profile, **OPTIONS)
    oracle = root / "oracle.json"
    dev.write_new(oracle, report)
    loss = diagnose(oracle, oracle_sha256=public.sha(oracle), control_profile=control_profile)
    if (loss["cases"], loss["answerable"], report["labelled_turns"]) != (50, 44, 79):
        raise ValueError("development counts changed")
    out = root / "export"
    out.mkdir()
    metrics = {k: report[k] for k in ("schema", "split", "retrieval_sha", "control_sha256",
               "selections_sha256", "dataset_sha256", "cases", "excluded", "labelled_turns",
               "outcomes", "metrics", "model_calls", "answer_accuracy", "quality_acceptance")}
    if control_profile is not None:
        metrics["control_profile"] = control_profile
    # Only anonymized, paired full-turn deltas, with no source identifiers.
    metrics["vs_turn_deltas"] = {
        arm: {row["case_id"]: row["scores"][arm]["full"] - row["scores"]["turn"]["full"]
              for row in report["per_case"]}
        for arm in ("turn_refill", "turn_prefix", "turn_replace", "turn_replace_guarded")
    }
    metrics["replacement_transitions"] = {
        row["case_id"]: row["replacement_transition"] for row in report["per_case"]
    }
    metrics["replacement_step_attribution"] = {
        row["case_id"]: row["replacement_step_attribution"] for row in report["per_case"]
    }
    for name in ("guarded_replacement_transition", "guarded_replacement_step_attribution"):
        metrics[name] = {row["case_id"]: row[name] for row in report["per_case"]}
    dev.write_new(out / "metrics.json", metrics)
    # The oracle replays and verifies the complete blind freeze before scoring.
    # Export only candidate ordinals and integer surrogate scores, never raw IDs.
    trace_report = dict(schema="v8-replacement-trace/1", model_calls=0,
                        control_sha256=frozen["control_sha256"],
                        candidate_sha256=frozen["candidate_sha256"],
                        projection_manifest_sha256=digest,
                        selections_sha256=report["selections_sha256"],
                        replacement_sha256=frozen["replacement_sha256"],
                        rows=frozen["replacement_traces"], guarded_rows=frozen["guarded_replacement_traces"])
    if control_profile is not None:
        trace_report["control_profile"] = control_profile
    dev.write_new(out / "replacement-trace.json", trace_report)
    dev.write_new(out / "loss.json", loss)
    dev.write_new(out / "loss-v2.json", reclassify_selection_only(loss))
    print(json.dumps({"cases": loss["cases"], "first_failure": loss["first_failure"]}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("project", "freeze", "score"))
    parser.add_argument("root", type=Path)
    parser.add_argument("--control-profile", choices=("r11-v2",))
    args = parser.parse_args()
    if args.stage == "freeze":
        asyncio.run(freeze(args.root, control_profile=args.control_profile))
    elif args.stage == "project":
        project(args.root)
    else:
        score(args.root, control_profile=args.control_profile)


if __name__ == "__main__":
    main()
