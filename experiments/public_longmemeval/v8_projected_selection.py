"""Run the historical V8 selector on a custodian-pinned development-only bundle.

Only the blind bundle and the two historical control files are needed. The
legacy full-prepared-file replay is deliberately unchanged. Mount this process
without evaluator files or held-out data; this entry point is not a sandbox.
"""
import argparse
from pathlib import Path

from . import v8_blind_projection as projection
from . import v8_selection as selection


def freeze_projected(root, candidates, matched, *, manifest_sha256, complete_turn_groups=False):
    """Freeze the five historical arms and optionally two complete-turn arms."""
    if type(complete_turn_groups) is not bool:
        raise ValueError("invalid complete-turn mode")
    if complete_turn_groups:
        from . import v8_turn_groups as groups
    if selection.sha(selection.PROTOCOL_DIR / "manifest.json") != selection.MANIFEST_SHA256:
        raise ValueError("protocol digest mismatch")
    manifest, queries, records = projection.load_blind_projection(
        root, manifest_sha256=manifest_sha256)
    selected = set(queries)
    prepared_hash = manifest["prepared_manifest_sha256"]
    trace, candidate_hash = selection.read_artifact(candidates)
    run, matched_hash = selection.read_artifact(matched)
    traced, paired = selection.controls(trace, run, selected, prepared_hash)
    if (trace["runner_sha256"] != selection.sha(Path(selection.ca.__file__))
            or run["runner_sha256"] != selection.sha(Path(selection.dev.__file__))):
        raise ValueError("retrieval runner changed")
    rows = {}
    for cid in sorted(selected):
        record = records.pop(cid)
        windows = selection.dev.make_windows(record, window_mode="turn-aligned")
        stages = traced[cid]["stages"]
        rows[cid] = selection.select(queries[cid]["question"], record["sessions"], windows,
                                     stages["reranked_exact"], stages["delivered_exact"])
        if complete_turn_groups:
            additions = groups.select(queries[cid]["question"], record["sessions"], windows,
                                      stages["reranked_exact"])
            if additions.keys() & rows[cid].keys():
                raise ValueError("ablation arm collision")
            rows[cid].update(additions)
    frozen = dict(schema="v8-projected-blind-selection/1",
                  retrieval_sha=trace["core_identity"]["git_revision"],
                  selector_sha256=selection.sha(Path(selection.__file__)),
                  projection_loader_sha256=selection.sha(Path(projection.__file__)),
                  projection_runner_sha256=selection.sha(Path(__file__)),
                  projection_manifest_sha256=manifest_sha256,
                  prepared_manifest_sha256=prepared_hash,
                  candidate_sha256=candidate_hash, matched_sha256=matched_hash,
                  control_sha256=selection.CONTROL_SHA256, rows=rows)
    if complete_turn_groups:
        frozen["schema"] = "v8-projected-blind-turn-groups/1"
        frozen["group_selector_sha256"] = selection.sha(Path(groups.__file__))
    return frozen, traced, paired


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("projection", "candidates", "matched", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--complete-turn-groups", action="store_true")
    args = parser.parse_args()
    frozen, _, _ = freeze_projected(args.projection, args.candidates, args.matched,
                                    manifest_sha256=args.manifest_sha256,
                                    complete_turn_groups=args.complete_turn_groups)
    selection.dev.write_new(args.output, frozen)


if __name__ == "__main__":
    main()
