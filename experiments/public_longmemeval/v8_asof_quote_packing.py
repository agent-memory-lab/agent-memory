"""Development-only extractive quote packing over the frozen time-visible pool.

This is a lexical hypothesis, not a proof of semantic sufficiency. It retains
source offsets and speaker/time metadata and never reads answer labels.
"""
import json
import re
from fractions import Fraction

from . import development_retrieval as dev
from . import v8_asof_reader_capacity as base
from .public_retrieval import DATASET_SHA256, sha

STOP = frozenset("a an the i me my you your he she it they them we our is are was were be been do did does have has had what which who where when how why can could would should of to in on at for from by with and or as about".split())
WORD = re.compile(r"[^\W_]+", re.UNICODE)
BOUNDARY = re.compile(r"(?<=[.!?])\s+|\n+")
DEPENDENT = re.compile(r"^(?:but|however|instead|actually|rather|except|unless|although|because|therefore|so|also|then|it|they|this|that|these|those|he|she)\b", re.I)


# These connectives may revise or restrict the immediately preceding claim.
# This is a conservative same-turn heuristic, not semantic conflict detection.
CORRECTIVE = re.compile(r"^(?:but|however|instead|actually|rather|except|unless|although|correction|to clarify|i meant)\b", re.I)


def terms(text):
    return set(WORD.findall(text.casefold())) - STOP


def quote_options(text, *, dependency_closure=False):
    """Whole turn, then exact contiguous sentence windows (no paraphrasing).

    Do not separate a sentence starting with an obvious connective/anaphor
    from its immediate predecessor. This is only a conservative heuristic.
    """
    prefix = text.find(": ") + 2
    if prefix < 2:
        raise ValueError("speaker missing")
    cuts, start = [], prefix
    for m in BOUNDARY.finditer(text, prefix):
        if start < m.start():
            cuts.append((start, m.start()))
        start = m.end()
    if start < len(text):
        cuts.append((start, len(text)))
    ranges = {(0, len(text))}
    for i, (a, b) in enumerate(cuts):
        left = i
        while left > 0 and DEPENDENT.match(text[cuts[left][0]:cuts[left][1]].lstrip()):
            left -= 1
        if not dependency_closure:
            ranges.add((cuts[left][0], b))
            if i+1 < len(cuts):
                ranges.add((cuts[left][0], cuts[i+1][1]))
            continue
        # A corrective/qualifying sentence and its predecessor are inseparable.
        # Other anaphors retain the previous backward-only dependency.
        # Close both ends of each contiguous candidate, including chains.
        for right in range(i, min(i + 2, len(cuts))):
            start_index, end_index = i, right
            while start_index > 0:
                first = text[cuts[start_index][0]:cuts[start_index][1]].lstrip()
                if not (DEPENDENT.match(first) or CORRECTIVE.match(first)):
                    break
                start_index -= 1
            while end_index + 1 < len(cuts):
                following = text[cuts[end_index+1][0]:cuts[end_index+1][1]].lstrip()
                if not CORRECTIVE.match(following):
                    break
                end_index += 1
            ranges.add((cuts[start_index][0], cuts[end_index][1]))
    for a, b in sorted(ranges):
        if a < b:
            yield a, b, text[a:b] if a == 0 else text[:prefix] + "[excerpt] " + text[a:b]


def pack(row, arm, sources, ranking, pool, encoders, *, dependency_closure=False):
    if set(encoders) != set(base.MODELS) or len(set(ranking)) != len(ranking):
        raise ValueError("invalid packing inputs")
    if not set(pool) <= set(ranking) <= sources.keys():
        raise ValueError("candidate outside frozen visible pool")
    qterms = terms(row["question"])
    options = []
    for rank, key in enumerate(ranking):
        if key not in pool:
            continue
        when, text = sources[key]
        for a, b, quote in quote_options(text, dependency_closure=dependency_closure):
            hit = terms(text[a:b]) & qterms
            # Keep full turns and the lexical sentence alternatives; do not
            # search answer labels or expand beyond the given pool.
            if a == 0 or hit:
                options.append((rank, key, a, b, when, quote, hit))
    def plan(items):
        ordered = sorted(items, key=lambda x: (x[0], x[2], x[3]))
        return dict(spans=[[x[1], x[2], x[3]] for x in ordered],
                    pieces=[[x[4], x[5]] for x in ordered])
    def counts(items):
        prompt = base.render(dict(row, arms={arm: plan(items)}), arm)
        ns = {name: encode(prompt)[1] for name, encode in encoders.items()}
        if any(type(n) is not int or n <= 0 for n in ns.values()):
            raise ValueError("invalid tokenizer count")
        return ns
    selected, covered, used = [], set(), set()
    current = counts([])
    while all(n <= base.CAP for n in current.values()):
        best = None
        for opt in options:
            rank, key, a, b, _, _, hit = opt
            if key in used:
                continue
            ns = counts(selected + [opt])
            if any(n > base.CAP for n in ns.values()):
                continue
            cost = max(1, max(ns[k]-current[k] for k in ns))
            # Novel question terms first, then a rank/length preference.
            # No claim that question term coverage equals evidence sufficiency.
            objective = (len(hit-covered), Fraction(len(hit)+1, (rank+1)*cost),
                         int(a == 0), -rank, -a, -b)
            if best is None or objective > best[0]:
                best = (objective, opt, ns)
        if best is None:
            break
        _, opt, current = best
        selected.append(opt)
        used.add(opt[1])
        covered.update(opt[6])
    result = plan(selected)
    return dict(result, counts=current, original_spans=len(set(pool)),
                dropped_spans=len(set(pool))-len(used))


def prepare(root, *, dependency_closure=False):
    from transformers import AutoTokenizer

    original = root / "reader-inputs.json"
    payload = json.loads(original.read_bytes())
    past = root / "past.json"
    if sha(past) != base.PAST or payload["control"] != base.PAST or payload["dataset"] != DATASET_SHA256:
        raise ValueError("control drift")
    old = json.loads(past.read_bytes())
    if old["control"] != base.CONTROL:
        raise ValueError("original control drift")
    selected, digest = dev.pinned_inputs(root / "prepared")
    if payload["prepared_manifest"] != digest:
        raise ValueError("prepared manifest drift")
    q = dev.read_selected(root / "prepared/queries.jsonl", selected)
    c = dev.read_selected(root / "prepared/corpus.jsonl", selected)
    rows = []
    encoders = {}
    for name, (_, revision) in base.MODELS.items():
        folder = root / name
        if (folder / "revision").read_text().strip() != revision:
            raise ValueError("tokenizer revision mismatch")
        tok = AutoTokenizer.from_pretrained(folder, local_files_only=True, trust_remote_code=False)
        encoders[name] = base.encoder_for(tok, name)
    for row, prior in zip(payload["rows"], old["rows"], strict=True):
        cid = row["case_id"]
        if row != base.frozen_arms(q[cid], c[cid], prior):
            raise ValueError("original blind input drift")
        sources, excluded = base.visible_sources(q[cid], c[cid])
        arms = {"empty": base.select_shared(row, "empty", encoders)}
        for arm in ("bm25", "role"):
            p = prior["arms"][arm]
            arms[arm] = pack(row, arm, sources, p["ranking"], p["pool"], encoders,
                             dependency_closure=dependency_closure)
        rows.append(dict(row, arms=arms))
    dev.write_new(root / "reader-inputs-shared.json",
                  dict(payload, rows=rows, original_input_sha=sha(original),
                       packing=("shared-frozen-pool-extractive-closure-v2"
                                if dependency_closure else "shared-frozen-pool-extractive-v1")))


if __name__ == "__main__":
    import argparse
    from pathlib import Path
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("--dependency-closure", action="store_true")
    args = p.parse_args()
    prepare(args.root, dependency_closure=args.dependency_closure)
