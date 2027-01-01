"""Development-only v2 versus explicit historical route; never accept a new control."""
import argparse
import asyncio
from copy import deepcopy
from pathlib import Path
import tempfile
import json

from . import candidate_attribution as ca, development_retrieval as dev
from . import v8_development_replay as runner, v8_selection as selection
from . import v8_window_oracle as oracle
from .core import core_identity

REJECTED_V2 = "a5f587fbfecfc2313e3d1cdc91782e5ff4dd75856a8304c3ce00b64a63f58e80"
PACKET = "packing-diagnostic.json"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def changed_stages(a, b):
    # Preserve candidate order; canonicalizing a mapping directly would lose it.
    return [s for s in ca.STAGES[:-1]
            if canonical(list(a["stages"][s].items())) != canonical(list(b["stages"][s].items()))]


def route(question):
    from agent_memory.domain import MemoryQuery, MemoryScope
    from agent_memory.retrieval.evidence_research_contracts import QueryContract

    query = MemoryQuery(MemoryScope("public-development-retrieval", session_id="one-case"),
                        question, limit=dev.ITEM_LIMIT, token_budget=dev.TOKEN_BUDGET,
                        include_current_state=False)
    return "v5" if QueryContract.independent_requirements(query) else "v2"


def verify_current(root, prepared_sha256, cohort):
    # controls() binds the prepared protocol, not the blind projection digest.
    if (prepared_sha256 != runner.MANIFEST_SHA256
            or runner.public.sha(runner.PROTOCOL_DIR / "manifest.json") != prepared_sha256):
        raise ValueError("prepared protocol digest mismatch")
    trace = json.loads((root / "candidates.json").read_bytes())
    matched = json.loads((root / "matched.json").read_bytes())
    if trace["core_identity"] != core_identity():
        raise ValueError("retrieval source changed")
    if (trace["runner_sha256"] != runner.public.sha(ca.__file__)
            or matched["runner_sha256"] != runner.public.sha(dev.__file__)):
        raise ValueError("retrieval runner changed")
    try:
        selection.controls(trace, matched, cohort, prepared_sha256)
    except selection.ControlDrift as error:
        if error.report["actual"] != REJECTED_V2:
            raise ValueError("unknown current control; diagnostic not authorized") from error
        if canonical(error.report) != canonical(json.loads((root / "control-drift.json").read_bytes())):
            raise ValueError("rejected control record changed") from error
    else:
        raise ValueError("historical control already passed; diagnostic unnecessary")
    return trace, matched


def load_blind(root):
    digest = (root / "blind.sha256").read_text(encoding="ascii")
    manifest, queries, corpus = runner.blind.load_blind_projection(root / "blind", manifest_sha256=digest)
    return digest, manifest, queries, corpus


async def freeze(root):
    if (root / runner.SOURCE).exists() or (root / "scoring.json").exists():
        raise ValueError("non-blind inputs")
    digest, manifest, queries, corpus = load_blind(root)
    prepared = manifest["prepared_manifest_sha256"]
    trace, matched = verify_current(root, prepared, set(queries))
    alternate, arms = deepcopy(trace), deepcopy(matched)
    rows = {r["case_id"]: r for r in alternate["rows"]}
    native = {r["case_id"]: r for r in arms["rows"] if r["arm"] == dev.ARMS[1]}
    versions, drift = {}, {}
    for cid in sorted(queries):
        question = queries[cid]["question"]
        version = versions[cid] = route(question)
        if version == "v2":
            continue
        windows = dev.make_windows(corpus[cid], window_mode="turn-aligned")
        with tempfile.TemporaryDirectory() as tmp:
            result = await ca.retrieve_case(question, windows, Path(tmp) / "trace.db",
                                            packing_version="v5")
            plain = await dev.native_arm(question, windows, Path(tmp) / "native.db",
                                         packing_version="v5")
        delivery = {k: plain[k] for k in selection.DELIVERY}
        if canonical(delivery) != canonical(result["delivery"]):
            raise ValueError("explicit v5 instrumentation changed delivery")
        changed = changed_stages(rows[cid], result)
        if changed:
            drift[cid] = changed
        rows[cid].update(result)
        native[cid].update(plain)
    if drift:
        dev.write_new(root / "packing-upstream-drift.json",
                      dict(schema="v8-packing-upstream-drift/1", split="development",
                           retrieval_sha=trace["core_identity"]["git_revision"],
                           rows=drift, quality_acceptance=False))
        raise ValueError("candidate stages differ; no fixed-pool scoring")
    try:
        selection.controls(alternate, arms, set(queries), prepared)
        historical_match = True
        historical_actual = selection.CONTROL_SHA256
    except selection.ControlDrift as error:
        historical_match = False
        historical_actual = error.report["actual"]
    dev.write_new(root / PACKET, dict(schema="v8-packing-diagnostic/1", split="development",
        retrieval_sha=trace["core_identity"]["git_revision"], blind_sha256=digest,
        candidates_sha256=runner.public.sha(root / "candidates.json"),
        matched_sha256=runner.public.sha(root / "matched.json"),
        current_control=REJECTED_V2, historical_control=selection.CONTROL_SHA256,
        historical_actual=historical_actual, historical_match=historical_match,
        versions=versions, alternate=alternate, arms=arms, quality_acceptance=False))


def score(root, frozen_sha256):
    from .v8_projected_oracle import load_scoring_projection
    from .answer_turn_coverage import turn_coverage
    from agent_memory.retrieval.packing import token_estimate

    # Bind all deliveries before decoding evaluator records.
    raw = runner.blind._read(root / PACKET, frozen_sha256)
    frozen = runner.blind._json(raw)
    digest, manifest, queries, corpus = load_blind(root)
    prepared = manifest["prepared_manifest_sha256"]
    trace, matched = verify_current(root, prepared, set(queries))
    if (frozen["schema"] != "v8-packing-diagnostic/1" or frozen["split"] != "development"
            or frozen["retrieval_sha"] != trace["core_identity"]["git_revision"]
            or frozen["blind_sha256"] != digest
            or frozen["current_control"] != REJECTED_V2
            or frozen["historical_control"] != selection.CONTROL_SHA256
            or frozen["quality_acceptance"] is not False
            or frozen["candidates_sha256"] != runner.public.sha(root / "candidates.json")
            or frozen["matched_sha256"] != runner.public.sha(root / "matched.json")
            or frozen["versions"] != {cid: route(q["question"]) for cid, q in queries.items()}):
        raise ValueError("diagnostic lineage mismatch")
    traced = {r["case_id"]: r for r in trace["rows"]}
    alt = {r["case_id"]: r for r in frozen["alternate"]["rows"]}
    if traced.keys() != alt.keys() or any(changed_stages(traced[c], alt[c]) for c in traced):
        raise ValueError("candidate pool changed after freeze")
    try:
        selection.controls(frozen["alternate"], frozen["arms"], set(queries), prepared)
        actual = selection.CONTROL_SHA256
    except selection.ControlDrift as error:
        actual = error.report["actual"]
    if actual != frozen["historical_actual"] or frozen["historical_match"] != (actual == selection.CONTROL_SHA256):
        raise ValueError("historical comparison changed")
    paired = {(r["case_id"], r["arm"]): r for r in matched["rows"]}
    alternate = {(r["case_id"], r["arm"]): r for r in frozen["arms"]["rows"]}
    for cid in sorted(queries):
        if canonical(paired[cid, dev.ARMS[0]]) != canonical(alternate[cid, dev.ARMS[0]]):
            raise ValueError("BM25 changed")
        if frozen["versions"][cid] == "v2" and canonical(paired[cid, dev.ARMS[1]]) != canonical(alternate[cid, dev.ARMS[1]]):
            raise ValueError("non-routed case changed")

    labels_path = root / "packing-scoring.json"
    dev.write_new(labels_path, dict(schema="v8-development-scoring/1",
        dataset_sha256=runner.public.DATASET_SHA256,
        development_ids_sha256=runner.blind.DEVELOPMENT_IDS_SHA256,
        blind_manifest_sha256=digest, prepared_manifest_sha256=runner.MANIFEST_SHA256,
        rows=runner.scoring_rows(runner.records(root))))
    gold, labels, clusters = load_scoring_projection(labels_path,
        scoring_sha256=runner.public.sha(labels_path), blind_sha256=digest,
        manifest=manifest, records=corpus)
    cases, changed = [], []
    for cid in sorted(queries):
        baseline = paired[cid, dev.ARMS[1]]
        other = alternate[cid, dev.ARMS[1]]
        differs = canonical({k: baseline[k] for k in selection.DELIVERY}) != canonical(
            {k: other[k] for k in selection.DELIVERY})
        if differs:
            changed.append(cid)
        turns, unusable = labels[cid]
        if gold[cid]["abstention"] or unusable or not turns:
            continue
        windows = dev.make_windows(corpus[cid], window_mode="turn-aligned")
        total = sum(map(len, turns.values()))
        available, maximum, _, _ = oracle.feasibility(windows, traced[cid]["stages"]["reranked_exact"], turns)
        scores = {}
        for name, row in (("native", baseline), ("explicit_legacy", other),
                          ("bm25", paired[cid, dev.ARMS[0]])):
            coverage = turn_coverage(row, windows, turns)
            used = sum(token_estimate(windows[w]["text"][a:b])
                       for w, spans in row["window_spans"].items() for a, b in spans)
            if used != row["estimated_content_tokens"] or used > dev.TOKEN_BUDGET:
                raise ValueError("delivery budget changed")
            hits = ca.original_turn_hits(row["window_spans"], windows, turns)
            full = sum(a == b for a, b in hits)
            if len(hits) != total or coverage["labelled_turn_full_fraction"] != full / total:
                raise ValueError("independent coverage disagreement")
            answer_ids = set(gold[cid]["answer_source_ids"])
            scores[name] = dict(full=full, tokens=used,
                                recall=len(answer_ids.intersection(row["ranking"])) / len(answer_ids))
        cases.append(dict(case_id=cid, question_type=gold[cid]["question_type"], turns=total,
                          candidate_full=available, whole_window_max=maximum, scores=scores,
                          explicit_version=frozen["versions"][cid], delivery_changed=differs))
    if (len(cases), sum(c["turns"] for c in cases)) != (44, 79):
        raise ValueError("development denominator changed")
    out = root / "packing-report.json"
    dev.write_new(out, dict(schema="v8-packing-diagnostic-report/1", split="development",
        retrieval_sha=frozen["retrieval_sha"], dataset_sha256=runner.public.DATASET_SHA256,
        frozen_sha256=frozen_sha256, current_control=REJECTED_V2,
        historical_control=selection.CONTROL_SHA256, historical_actual=actual,
        historical_match=frozen["historical_match"], cases=44, excluded=6, labelled_turns=79,
        explicit_v5_cases=sum(v == "v5" for v in frozen["versions"].values()),
        changed_case_ids=changed, metrics=oracle.summarize(cases, clusters), per_case=cases,
        model_calls=0, answer_accuracy=None, quality_acceptance=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("freeze", "score"))
    parser.add_argument("root", type=Path)
    parser.add_argument("--frozen-sha256")
    args = parser.parse_args()
    if args.stage == "freeze":
        asyncio.run(freeze(args.root))
    else:
        if not args.frozen_sha256:
            parser.error("score requires frozen SHA-256")
        score(args.root, args.frozen_sha256)


if __name__ == "__main__":
    main()
