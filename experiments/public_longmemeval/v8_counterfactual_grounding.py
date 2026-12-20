"""V8-26 counterfactual grounding diagnostic, development only.

Same Reader and frozen evidence as the earlier four-arm control. No labels enter
selection or inference. Raw predictions remain in process memory; only literal
hashes, source occurrence flags and aggregate counts are written. A literal
occurrence or a changed answer under source removal is NOT entailment.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
from . import development_retrieval as dev
from . import v8_asof_reader_capacity as base
from . import v8_full_turn_priority as packing
from . import v8_gold_turn_reader as gold
from .public_retrieval import DATASET_SHA256, sha

SCHEMA = "v8-counterfactual-grounding/1"
ARMS = ("bm25_shared", "bm25_rank", "role_shared", "role_rank")


def occurs(answer, text):
    a = " ".join(answer.casefold().split())
    t = " ".join(text.casefold().split())
    if not a or not any(c.isalnum() for c in a):
        return False
    return re.search(r"(?<!\w)" + re.escape(a) + r"(?!\w)", t) is not None


def source_text(source, start, end):
    # Exclude role prefix and all rendering metadata from the copy diagnostic.
    text = source[1]
    prefix = text.find(": ") + 2
    if not text.startswith(("user: ", "assistant: ")):
        raise ValueError("unexpected source role")
    return text[max(start, prefix):end]


def self_test():
    assert occurs("Paris", "I moved to PARIS.")
    assert not occurs("Paris", "Parisian")
    assert occurs("New York", "New\nYork")
    assert not occurs("", "hello")
    assert source_text(("2020", "user: Paris"), 0, 11) == "Paris"
    assert source_text(("2020", "user: Paris"), 0, 4) == ""
    assert not occurs("user", source_text(("2020", "user: Paris"), 0, 11))


def run(root):
    from transformers import AutoTokenizer
    from .v8_question_first_probe import WEIGHT
    self_test()
    if sha(root/"past.json") != base.PAST:
        raise ValueError("frozen candidate digest mismatch")
    old = json.loads((root/"past.json").read_bytes())
    ids, manifest = dev.pinned_inputs(root/"prepared")
    if len(ids) != 50 or old["control"] != base.CONTROL or [r["case_id"] for r in old["rows"]] != sorted(ids):
        raise ValueError("cohort drift")
    q = dev.read_selected(root/"prepared/queries.jsonl", ids)
    c = dev.read_selected(root/"prepared/corpus.jsonl", ids)
    encode, generate, model = base.load_model("flan", root/"flan")
    expected = {"config.json", "model.safetensors", "revision", "special_tokens_map.json",
                "spiece.model", "tokenizer.json", "tokenizer_config.json"}
    if (model["files"].get("model.safetensors") != WEIGHT
            or set(model["files"]) != expected
            or model["torch"] != "2.7.1+cpu" or model["transformers"] != "4.53.2"):
        raise ValueError("Reader file set or runtime drift before inference")
    folder = root/"qwen"
    if (folder/"revision").read_text().strip() != base.MODELS["qwen"][1]:
        raise ValueError("tokenizer revision drift")
    tok = AutoTokenizer.from_pretrained(folder, local_files_only=True, trust_remote_code=False)
    enc = dict(flan=encode, qwen=base.encoder_for(tok, "qwen"))
    # Construct every primary plan before any Reader calls. Diagnostic removals
    # depend only on the proposed answer and already-approved source intervals.
    cases = []
    for prior in old["rows"]:
        cid = prior["case_id"]
        frozen = base.frozen_arms(q[cid], c[cid], prior)
        sources, excluded = base.visible_sources(q[cid], c[cid])
        plans = {}
        for arm in ("bm25", "role"):
            shared = base.select_shared(frozen, arm, enc, base.CAP)
            rank, _, _ = packing.whole_plan(q[cid], sources, prior["arms"][arm], enc, False)
            for name, plan in ((arm+"_shared", shared), (arm+"_rank", rank)):
                if any(k not in prior["arms"][arm]["pool"] or k in excluded for k,_,_ in plan["spans"]):
                    raise ValueError("unapproved source")
                plans[name] = plan
        cases.append((cid, frozen, sources, plans))
    rows = []
    use = Counter()
    for cid, frozen, sources, plans in cases:
        cache = {}
        def invoke(p):
            if p not in cache:
                raw = []
                def capture(inputs):
                    answer, n = generate(inputs)
                    raw.append(answer)
                    return answer, n
                obs = base.observe(p, encode, capture, base.CAP)
                cache[p] = (obs, raw[0] if raw else "")
                use.update({k:obs[k] for k in ("calls","input","output")})
            return cache[p]
        def render(plan):
            return base.render(dict(frozen, arms={"x": plan}), "x")
        empty = dict(spans=[], pieces=[])
        no_memory, _ = invoke(render(empty))
        results = {}
        for arm, plan in plans.items():
            spans = plan["spans"]
            o, answer = invoke(render(plan) if spans else None)
            if spans and (o["calls"] != 1 or o["input"] != encode(render(plan))[1]):
                raise ValueError("primary dispatch drift")
            matching = [i for i,(k,a,b) in enumerate(spans)
                        if o["status"] == "hypothesis" and occurs(answer, source_text(sources[k],a,b))]
            same_empty = bool(o["literal"] and o["literal"] == no_memory["literal"])
            changed = None
            if matching:
                kept = [i for i in range(len(spans)) if i not in matching]
                reduced = {key:[plan[key][i] for i in kept] for key in ("spans","pieces")}
                # Do not silently truncate or count an over-budget skipped call
                # as evidence of sensitivity.
                cf, _ = invoke(render(reduced))
                if cf["calls"] == 1:
                    changed = cf["literal"] != o["literal"]
            results[arm] = dict(observation=o, copied=bool(matching),
                                same_no_memory=same_empty, changed_after_removal=changed)
        rows.append(dict(case_id=cid,no_memory=no_memory,arms=results))
    if use["calls"] > 450 or use["input"] > 450*base.CAP or use["output"] > 450*base.OUTPUT:
        raise ValueError("aggregate diagnostic budget exceeded")
    path = root/"grounding-receipts.json"
    dev.write_new(path,dict(schema=SCHEMA,source=base.PAST,dataset=DATASET_SHA256,
                            prepared_manifest=manifest,model=model,rows=rows,usage=dict(use)))
    print("GROUNDING_FROZEN",json.dumps(dict(usage=use,receipt_sha=sha(path)),sort_keys=True))


def score(root, data, digest):
    path = root/"grounding-receipts.json"
    if sha(path)!=digest:
        raise ValueError("receipt drift")
    p=json.loads(path.read_bytes())
    ids=json.loads((Path(__file__).parent/"protocol/development.case-ids.json").read_bytes())
    truth=gold.references(data,ids)
    prior=json.loads((root/"joint-premise-sanitized-score.json").read_bytes())
    if (p["schema"]!=SCHEMA or p["source"]!=base.PAST or p["dataset"]!=DATASET_SHA256
            or prior["summary"]["schema"]!="v8-joint-premises/1"
            or p["model"]!=prior["summary"]["model"]
            or [r["case_id"] for r in p["rows"]]!=sorted(ids)):
        raise ValueError("protocol or Reader identity drift")
    prev={r["case_id"]:r for r in prior["cases"]}
    if set(prev)!=set(ids):
        raise ValueError("prior cohort drift")
    totals, rows, diffs = {}, [], {}
    for r in p["rows"]:
        cid=r["case_id"]
        raw=truth[cid]
        abstain="_abs" in raw["question_id"]
        ref,_=base.reference_literal(raw["answer"])
        if set(r["arms"])!=set(ARMS):
            raise ValueError("arm drift")
        empty=r["no_memory"]
        row=dict(case_id=cid,category=raw["question_type"],answerable=not abstain,
                 no_memory_hit=int(not abstain and bool(ref) and empty["literal"]==ref),arms={})
        for arm, rec in r["arms"].items():
            o=rec["observation"]
            a=prev[cid]["arms"][arm]
            hit=int(not abstain and bool(ref) and o["literal"]==ref)
            if hit!=a["literal"] or any(o[k]!=a[k] for k in ("calls","input","output")):
                raise ValueError("primary control did not reproduce")
            proposal=o["status"]=="hypothesis"
            gate=proposal and rec["copied"] and rec["changed_after_removal"] is True and not rec["same_no_memory"]
            m=dict(cases=1,answerable=int(not abstain),literal=hit,
                   proposal=int(proposal),copied=int(rec["copied"]),
                   same_no_memory=int(rec["same_no_memory"]),
                   removal_tested=int(rec["changed_after_removal"] is not None),
                   changed=int(rec["changed_after_removal"] is True),
                   gate_pass=int(gate),gate_literal=int(gate and hit),
                   false_proposal=int(abstain and proposal),
                   gate_false_proposal=int(abstain and gate),
                   answerable_withheld=int(not abstain and proposal and not gate))
            totals.setdefault(arm,Counter()).update(m)
            if not abstain:
                diffs.setdefault(arm,[]).append(m["gate_literal"]-hit)
            row["arms"][arm]=m
        rows.append(row)
    summary=dict(schema=SCHEMA,receipt_sha=digest,usage=p["usage"],totals=totals,
                 no_memory_literal=sum(r["no_memory_hit"] for r in rows),
                 paired={k:base.paired(v) for k,v in diffs.items()},
                 answer_accuracy=None,citation_entailment=None)
    dev.write_new(root/"grounding-sanitized-score.json",dict(summary=summary,rows=rows))
    print("GROUNDING_SUMMARY",json.dumps(summary,sort_keys=True))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage",choices=("self-test","run","score"))
    p.add_argument("root",type=Path)
    p.add_argument("--data",type=Path)
    p.add_argument("--digest")
    a=p.parse_args()
    if a.stage=="self-test":
        self_test()
    elif a.stage=="run":
        run(a.root)
    else:
        score(a.root,a.data,a.digest)
