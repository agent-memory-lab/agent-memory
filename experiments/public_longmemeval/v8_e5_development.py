"""V8-28 CPU-only comparison. The evaluator acquires labels after a frozen run."""
import argparse
import asyncio
from dataclasses import asdict
from math import ceil
from pathlib import Path
from time import perf_counter

from . import v8_dense_replay as dense, v8_development_replay as prep, v8_e5_cpu as e5
from . import v8_e5_selection as selection
from .core import core_identity
from .v8_blind_projection import _json, _read, load_blind_projection
from .development_retrieval import write_new
from .public_retrieval import sha

SCHEMA = "v8-e5-small-v2-full-pool/3"


def specification(manifest):
    return dense.SemanticVectorSpec("onnx-cpu", e5.MODEL_ID, e5.DIMENSIONS, "l2",
                                    "query-passage/" + dense.digest(manifest))


async def compare_case(encoder, record, query):
    spec = specification(encoder.manifest)
    windows = dense._windows(record, query, spec.dimension)
    sid = dense.digest(asdict(spec))
    cid = query["case_id"]
    requests = [dense.VectorInput(sid, cid, "query", "", query["question"])]
    requests.extend(dense.VectorInput(sid, cid, "document", wid, w["text"]) for wid, w in windows.items())
    vectors = await encoder.embed_for_retrieval(requests[0].text, [x.text for x in requests[1:]])
    frozen = {x.key: dense.EmbeddingResponse(sid, x.key, tuple(v))
              for x, v in zip(requests, vectors, strict=True)}

    def lookup(request):
        return frozen.pop(request.key)

    trace, _ = dense.compare(record, query, spec=spec, query_lookup=lookup, document_lookup=lookup)
    if frozen or len(requests) != trace["vector_count"]:
        raise ValueError("incomplete vector accounting")
    return trace


def identity(blind_sha):
    return dict(schema=SCHEMA, split="development", blind_sha256=blind_sha,
                dataset_sha256=prep.public.DATASET_SHA256, revision=core_identity()["git_revision"],
                module_sha256=sha(__file__), encoder_sha256=sha(e5.__file__),
                ranker_sha256=sha(dense.__file__), selector_sha256=sha(selection.__file__),
                group_selector_sha256=sha(selection.v8_turn_groups.__file__), include_groups=True,
                paid_api_calls=0, model_api_cost_usd=0)


def load_inputs(root):
    blind_sha = (root / "blind.sha256").read_text(encoding="ascii")
    manifest, queries, records = load_blind_projection(root / "blind", manifest_sha256=blind_sha)
    return blind_sha, manifest, queries, records


async def freeze(root):
    if any((root / name).exists() for name in (prep.SOURCE, "scoring.json", "trace.json")):
        raise ValueError("expected a fresh blind workspace")
    blind_sha, _, queries, records = load_inputs(root)
    started = perf_counter()
    encoder = e5.E5CPU(root / "model")
    init_seconds = perf_counter() - started
    traces, seconds, selections = {}, [], {}
    for i, cid in enumerate(sorted(queries), 1):
        started = perf_counter()
        record, query = records.pop(cid), queries[cid]
        traces[cid] = await compare_case(encoder, record, query)
        seconds.append(perf_counter() - started)
        windows = dense.dev.make_windows(record, window_mode="turn-aligned")
        selections[cid] = selection.select(record, query, windows, traces[cid]["arms"],
                                           include_groups=True)
        print(f"Completed {i} blind cases", flush=True)
    if len(traces) != 50 or sum(t["vector_count"] for t in traces.values()) != encoder.stats["inputs"]:
        raise ValueError("wrong cohort or vector count")
    # Cold document encoding and all four ranks together. Not online latency.
    times = {f"p{p}": sorted(seconds)[ceil(len(seconds) * p / 100) - 1] for p in (50, 95)}
    write_new(root / "trace.json", dict(identity=identity(blind_sha), model=encoder.manifest,
        model_init_seconds=init_seconds, encode_and_all_ranks_seconds=times,
        stats=dict(encoder.stats), traces=traces, selections=selections))


def score(root, expected_sha):
    from .v8_e5_score import score_cases
    from .v8_projected_oracle import load_scoring_projection

    blind_sha, manifest, queries, records = load_inputs(root)
    run = _json(_read(root / "trace.json", expected_sha))
    traces = run.pop("traces")
    selections = run.pop("selections")
    if type(selections) is not dict or selections.keys() != queries.keys():
        raise ValueError("incomplete frozen selection cohort")
    model = run["model"]
    space = dense.digest(asdict(specification(model)))
    if (dense.digest(run["identity"]) != dense.digest(identity(blind_sha))
            or model["model_sha256"] != e5.MODEL_SHA256 or model["tokenizer_sha256"] != e5.TOKENIZER_SHA256
            or model["revision"] != e5.MODEL_REVISION or traces.keys() != queries.keys()
            or any(t["space_id"] != space for t in traces.values())
            or sum(t["vector_count"] for t in traces.values()) != run["stats"]["inputs"]):
        raise ValueError("frozen inputs or vector space changed")
    labels = root / "scoring.json"
    write_new(labels, dict(schema="v8-development-scoring/1", dataset_sha256=prep.public.DATASET_SHA256,
        development_ids_sha256=prep.blind.DEVELOPMENT_IDS_SHA256, blind_manifest_sha256=blind_sha,
        prepared_manifest_sha256=prep.MANIFEST_SHA256, rows=prep.scoring_rows(prep.records(root))))
    gold, turns, clusters = load_scoring_projection(labels, scoring_sha256=sha(labels),
        blind_sha256=blind_sha, manifest=manifest, records=records)
    result = score_cases(traces, records, gold, turns, clusters, queries=queries, selections=selections,
                         include_groups=True)
    if (result["cases"], result["labelled_turns"], len(traces)) != (44, 79, 50):
        raise ValueError("development denominators changed")
    write_new(root / "report.json", dict(**run, frozen_sha256=expected_sha, result=result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("freeze", "score"))
    parser.add_argument("root", type=Path)
    parser.add_argument("--trace-sha256")
    args = parser.parse_args()
    if args.stage == "freeze":
        asyncio.run(freeze(args.root))
    else:
        score(args.root, args.trace_sha256)
