"""Run the historical V8 selector on a custodian-pinned development-only bundle.

Only the blind bundle and the two historical control files are needed. The
legacy full-prepared-file replay is deliberately unchanged. Mount this process
without evaluator files or held-out data; this entry point is not a sandbox.
"""
import argparse
from pathlib import Path

from . import v8_blind_projection as projection
from . import v8_selection as selection
from . import v8_turn_groups as groups
from . import v8_replacement as replacement


def freeze_projected(root, candidates, matched, *, manifest_sha256, han_turns=False,
                     ordered_turns=False, turn_groups=False, prefix_fill=False, control_profile=None,
                     replace_turns=False):
    """Freeze controls and explicitly selected extensions against one blind projection."""
    if type(replace_turns) is not bool or (replace_turns and not ordered_turns):
        raise ValueError("replacement requires ordered turns")
    if type(turn_groups) is not bool:
        raise ValueError("turn_groups must be boolean")
    if selection.sha(selection.PROTOCOL_DIR / "manifest.json") != selection.MANIFEST_SHA256:
        raise ValueError("protocol digest mismatch")
    manifest, queries, records = projection.load_blind_projection(
        root, manifest_sha256=manifest_sha256)
    selected = set(queries)
    prepared_hash = manifest["prepared_manifest_sha256"]
    trace, candidate_hash = selection.read_artifact(candidates)
    run, matched_hash = selection.read_artifact(matched)
    pin = selection.expected_control(control_profile)
    if control_profile is None:
        traced, paired = selection.controls(trace, run, selected, prepared_hash)
    else:
        traced, paired = selection.controls(trace, run, selected, prepared_hash,
                                           control_profile=control_profile)
    if (trace["runner_sha256"] != selection.sha(Path(selection.ca.__file__))
            or run["runner_sha256"] != selection.sha(Path(selection.dev.__file__))):
        raise ValueError("retrieval runner changed")
    rows, replacement_traces, guarded_traces = {}, {}, {}
    for cid in sorted(selected):
        record = records.pop(cid)
        windows = selection.dev.make_windows(record, window_mode="turn-aligned")
        stages = traced[cid]["stages"]
        rows[cid] = selection.select(queries[cid]["question"], record["sessions"], windows,
                                     stages["reranked_exact"], stages["delivered_exact"],
                                     han_turns=han_turns, ordered_turns=ordered_turns, prefix_fill=prefix_fill)
        if replace_turns:
            replacement_traces[cid] = {}
            rows[cid]["turn_replace"] = replacement.select(
                queries[cid]["question"], record["sessions"], windows,
                stages["reranked_exact"], rows[cid]["turn_ordered"], trace=replacement_traces[cid])
            guarded_traces[cid] = {}
            rows[cid]["turn_replace_guarded"] = replacement.select(
                queries[cid]["question"], record["sessions"], windows,
                stages["reranked_exact"], rows[cid]["turn_ordered"],
                trace=guarded_traces[cid], guarded=True)
        if turn_groups:
            extra = groups.select(queries[cid]["question"], record["sessions"], windows,
                                  stages["reranked_exact"])
            if rows[cid].keys() & extra.keys():
                raise ValueError("ablation arm collision")
            rows[cid].update(extra)
    frozen = dict(schema="v8-projected-blind-selection/1",
                  retrieval_sha=trace["core_identity"]["git_revision"],
                  selector_sha256=selection.sha(Path(selection.__file__)),
                  projection_loader_sha256=selection.sha(Path(projection.__file__)),
                  projection_runner_sha256=selection.sha(Path(__file__)),
                  projection_manifest_sha256=manifest_sha256,
                  prepared_manifest_sha256=prepared_hash,
                  candidate_sha256=candidate_hash, matched_sha256=matched_hash,
                  control_sha256=pin, rows=rows)
    if control_profile is not None:
        frozen["control_profile"] = control_profile
    schema = "v8-projected-turn-delivery/1"
    selection.pin_options(frozen, han_turns, ordered_turns, schema=schema)
    if turn_groups:
        frozen.update(schema=schema, turn_groups=True, group_selector_sha256=selection.sha(groups.__file__),
                      bm25_sha256=selection.sha(selection.public_retrieval.__file__))
    if prefix_fill:
        frozen.update(prefix_fill=True, bm25_sha256=selection.sha(selection.public_retrieval.__file__))
    if replace_turns:
        frozen.update(replace_turns=True, replacement_traces=replacement_traces,
                      guarded_replacement_traces=guarded_traces,
                      replacement_sha256=selection.sha(replacement.__file__),
                      analyzer_sha256=selection.sha(selection.analyzer.__file__),
                      group_selector_sha256=selection.sha(groups.__file__))
    return frozen, traced, paired


def add_options(parser):
    selection.add_turn_options(parser)
    parser.add_argument("--prefix-fill", action="store_true", help="Compare role-aware prefix packing")
    parser.add_argument("--turn-groups", action="store_true", help="Add complete turn groups")
    parser.add_argument("--replace-turns", action="store_true", help="Compare bounded evidence replacement")
    parser.add_argument("--control-profile", choices=("r11-v2",), help="Explicit R11 development pin")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("projection", "candidates", "matched", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    add_options(parser)
    args = parser.parse_args()
    frozen, _, _ = freeze_projected(args.projection, args.candidates, args.matched,
                                    manifest_sha256=args.manifest_sha256, han_turns=args.han_turns,
                                    ordered_turns=args.ordered_turns, turn_groups=args.turn_groups,
                                    prefix_fill=args.prefix_fill, control_profile=args.control_profile,
                                    replace_turns=args.replace_turns)
    selection.dev.write_new(args.output, frozen)


if __name__ == "__main__":
    main()
