"""V8-26 fixed-pool joint premise coverage ablation; development only."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from . import development_retrieval as dev
from . import v8_asof_reader_capacity as base
from . import v8_gold_turn_reader as gold
from . import v8_joint_premises as premises
from .public_retrieval import DATASET_SHA256, sha

SCHEMA = "v8-joint-premises/1"
POLICIES = ("shared", "rank", "premise")
ARMS = ("bm25", "role")
CAP = 256


def whole_plan(query, sources, old, encoders, prefer_touched):
    ranking, pool = old["ranking"], old["pool"]
    if (len(ranking) != len(set(ranking)) or len(pool) != len(set(pool))
            or not set(pool) <= set(ranking) or not set(pool) <= sources.keys()
            or len(pool) > 64):
        raise ValueError("fixed candidate pool invalid")
    order = [k for k in ranking if k in set(pool)]
    spans = old["plans"]["256"]["spans"]
    touched = {s[0] for s in spans}
    if not touched <= set(pool):
        raise ValueError("frozen plan outside pool")
    priority = sorted(order, key=lambda k: k not in touched) if prefer_touched else order

    def render(keys):
        keys = [k for k in order if k in keys]
        arm = dict(spans=[[k, 0, len(sources[k][1])] for k in keys],
                   pieces=[list(sources[k]) for k in keys])
        view = dict(query, arms={"x": arm})
        p = base.render(view, "x")
        n = {k: fn(p)[1] for k, fn in encoders.items()}
        if set(n) != set(base.MODELS) or any(type(v) is not int or v <= 0 for v in n.values()):
            raise ValueError("invalid real tokenizer count")
        return arm, p, n

    selected = []
    for k in priority:
        if max(render(selected + [k])[2].values()) <= CAP:
            selected.append(k)
    arm, prompt, counts = render(selected)
    if selected and max(counts.values()) > CAP:
        raise ValueError("final budget exceeded")
    return arm, prompt, counts


def preserve_plan(query, sources, old, baseline, encoders):
    """Expand selected spans in place and then add whole sources; never drop a
    baseline span.  No labels, predictions, or candidate expansion.
    """
    ranking, pool = old["ranking"], old["pool"]
    allowed = set(pool)
    if (len(ranking) != len(set(ranking)) or len(pool) != len(allowed)
            or not allowed <= set(ranking) or not allowed <= sources.keys()
            or len(pool) > 64):
        raise ValueError("fixed candidate pool invalid")
    original = [list(s) for s in baseline["spans"]]
    if len(original) != len(baseline["pieces"]):
        raise ValueError("baseline span/piece mismatch")
    used = set()
    for (key, a, b), piece in zip(original, baseline["pieces"]):
        if (key in used or key not in allowed or type(a) is not int
                or type(b) is not int or not 0 <= a < b <= len(sources[key][1])
                or list(piece) != [sources[key][0], sources[key][1][a:b]]):
            raise ValueError("invalid preserved span")
        used.add(key)

    def render(spans):
        pieces = [[sources[k][0], sources[k][1][a:b]] for k,a,b in spans]
        arm = dict(spans=spans, pieces=pieces)
        prompt = base.render(dict(query, arms={"x": arm}), "x")
        counts = {k: fn(prompt)[1] for k,fn in encoders.items()}
        if (set(counts) != set(base.MODELS)
                or any(type(n) is not int or n <= 0 for n in counts.values())):
            raise ValueError("invalid real tokenizer count")
        return arm, prompt, counts

    selected = original[:]
    if selected and max(render(selected)[2].values()) > CAP:
        raise ValueError("baseline exceeds cap")
    # Retain exact relative order of baseline spans; expand each atomically.
    for i, (k, a, b) in enumerate(original):
        full = [k, 0, len(sources[k][1])]
        if full == selected[i]:
            continue
        proposal = selected[:i] + [full] + selected[i+1:]
        if max(render(proposal)[2].values()) <= CAP:
            selected = proposal
    for k in ranking:
        if k not in allowed or k in used:
            continue
        proposal = selected + [[k, 0, len(sources[k][1])]]
        if max(render(proposal)[2].values()) <= CAP:
            selected = proposal
            used.add(k)
    final, prompt, counts = render(selected)
    for (key, a, b), (k, i, j) in zip(original, selected):
        if key != k or not i <= a < b <= j:
            raise ValueError("baseline coverage or order lost")
    if len(selected) < len(original) or (selected and max(counts.values()) > CAP):
        raise ValueError("preservation/budget invariant")
    return final, prompt, counts


def self_test():
    dt = "2026-01-01T00:00:00+00:00"
    q = dict(case_id="x", question="city?", question_date=dt)
    src = {"a": (dt, "user: " + "x"*80), "b": (dt, "user: Paris")}
    old = dict(ranking=["a","b"], pool=["a","b"],
               plans={"256": {"spans": [["b",0,8]]}})
    enc = {k: lambda p: (None, 200 + sum(len(t) for _, t in src.values() if t in p))
           for k in base.MODELS}
    for v in (False, True):
        arm, p, n = whole_plan(q,src,old,enc,v)
        assert arm["spans"] == [["b",0,len(src["b"][1])]] and max(n.values()) <= CAP
    enc = {k: lambda p: (None, 200 + 40*sum(t in p for _,t in src.values())) for k in base.MODELS}
    assert whole_plan(q,src,old,enc,False)[0]["spans"][0][0] == "a"
    assert whole_plan(q,src,old,enc,True)[0]["spans"][0][0] == "b"
    # Full rank would replace useful b with a. Preservation must never do so.
    baseline = dict(spans=[["b",0,len(src["b"][1])]],pieces=[list(src["b"])])
    assert preserve_plan(q,src,old,baseline,enc)[0]["spans"] == baseline["spans"]
    # Partial b can expand with slack; earlier baseline substring remains present.
    partial = dict(spans=[["b",0,8]], pieces=[[dt,src["b"][1][:8]]])
    enc2 = {k: lambda p: (None, 200 + sum(len(t) for _,t in src.values() if t in p))
            for k in base.MODELS}
    assert preserve_plan(q,src,old,partial,enc2)[0]["spans"] == baseline["spans"]
    # Source text mismatch must fail closed.
    try:
        preserve_plan(q,src,old,dict(partial,pieces=[[dt,"tampered"]]),enc2)
    except ValueError:
        pass
    else:
        raise AssertionError("tampered baseline accepted")
    try:
        whole_plan(q,src,dict(old,pool=["future"]),enc,True)
    except ValueError:
        pass
    else:
        raise AssertionError("unapproved source accepted")


def run(root):
    from transformers import AutoTokenizer

    self_test()
    premises.self_test()
    if sha(root/"past.json") != base.PAST:
        raise ValueError("historical candidate artifact drift")
    old = json.loads((root/"past.json").read_bytes())
    if old["control"] != base.CONTROL:
        raise ValueError("candidate protocol drift")
    ids, manifest = dev.pinned_inputs(root/"prepared")
    if len(ids) != 50 or [r["case_id"] for r in old["rows"]] != sorted(ids):
        raise ValueError("development cohort drift")
    q = dev.read_selected(root/"prepared/queries.jsonl", ids)
    c = dev.read_selected(root/"prepared/corpus.jsonl", ids)
    encode, generate, model = base.load_model("flan", root/"flan")
    if model != json.loads((root/"gold-flan.json").read_bytes())["model"]:
        raise ValueError("Reader revision or runtime drift")
    folder = root/"qwen"
    if (folder/"revision").read_text().strip() != base.MODELS["qwen"][1]:
        raise ValueError("Qwen tokenizer revision drift")
    tok = AutoTokenizer.from_pretrained(folder, local_files_only=True, trust_remote_code=False)
    encoders = dict(flan=encode, qwen=base.encoder_for(tok,"qwen"))
    rows = []
    actual_calls = 0
    actual_input = 0
    actual_output = 0
    for prior in old["rows"]:
        cid = prior["case_id"]
        frozen = base.frozen_arms(q[cid],c[cid],prior)
        sources, excluded = base.visible_sources(q[cid],c[cid])
        results, cache = {}, {}
        for arm in ARMS:
            baseline = base.select_shared(frozen,arm,encoders,CAP)
            shared_prompt = base.render(dict(frozen,arms={arm:baseline}),arm)
            plans = {"shared": (baseline,shared_prompt,baseline["counts"])}
            plans["rank"] = whole_plan(q[cid],sources,prior["arms"][arm],encoders,False)
            plans["premise"] = premises.joint_plan(q[cid],sources,prior["arms"][arm],encoders)
            for policy,(plan,prompt,counts) in plans.items():
                spans = plan["spans"]
                if any(k not in prior["arms"][arm]["pool"] or k in excluded for k,_,_ in spans):
                    raise ValueError("candidate or cutoff violation")
                if spans and max(counts.values()) > CAP:
                    raise ValueError("dispatch budget exceeded")
                digest = hashlib.sha256(prompt.encode()).hexdigest() if spans else None
                reuse = digest in cache
                if reuse:
                    obs = cache[digest]
                else:
                    obs = base.observe(prompt if spans else None,encode,generate,CAP)
                    cache[digest] = obs
                    actual_calls += obs["calls"]
                    actual_input += obs["input"]
                    actual_output += obs["output"]
                if spans and (obs["calls"] != 1 or obs["input"] != counts["flan"]):
                    raise ValueError("Reader dispatch receipt drift")
                results[arm+"_"+policy] = dict(spans=spans,counts=counts,observation=obs,
                                                prompt_sha=digest,reused=reuse)
        rows.append(dict(case_id=cid,excluded=sorted(excluded),arms=results))
    if actual_calls > 300 or actual_input > 300*CAP or actual_output > 300*base.OUTPUT:
        raise ValueError("run budget exceeded")
    path = root/"joint-premise-receipts.json"
    dev.write_new(path,dict(schema=SCHEMA,source=base.PAST,dataset=DATASET_SHA256,
                            prepared_manifest=manifest,model=model,rows=rows,
                            actual_calls=actual_calls,actual_input=actual_input,
                            actual_output=actual_output))
    print("JOINT_PREMISE_FROZEN",json.dumps(dict(cases=len(rows),calls=actual_calls,
          input=actual_input,output=actual_output,receipt_sha=sha(path)),sort_keys=True),flush=True)


def score(root,data,digest):
    path = root/"joint-premise-receipts.json"
    if sha(path) != digest:
        raise ValueError("receipt changed")
    p = json.loads(path.read_bytes())
    ids = json.loads((Path(__file__).parent/"protocol/development.case-ids.json").read_bytes())
    truth = gold.references(data,ids)
    if (p["schema"] != SCHEMA or p["source"] != base.PAST or p["dataset"] != DATASET_SHA256
            or [r["case_id"] for r in p["rows"]] != sorted(ids)):
        raise ValueError("receipt identity drift")
    totals, paired, cases = {}, {}, []
    for r in p["rows"]:
        raw = truth[r["case_id"]]
        abstain = "_abs" in raw["question_id"]
        labels = {} if abstain else base.label_spans(raw)
        visible = bool(labels) and not set(labels).intersection(r["excluded"])
        ref,_ = base.reference_literal(raw["answer"]) if labels else (None,None)
        scores = {}
        for arm, rec in r["arms"].items():
            o = rec["observation"]
            full,complete = base.coverage(rec["spans"],labels)
            hit = int(bool(ref) and ref == o["literal"])
            m = dict(cases=1,visible=int(visible),answerable=int(bool(labels)),
                turns=full,complete=complete,visible_complete=complete*int(visible),
                comparable=int(bool(ref)),literal=hit,visible_literal=hit*int(visible),
                calls=o["calls"],input=o["input"],output=o["output"],
                no_plan=int(o["status"]=="no_plan"),
                false_proposal=int(abstain and o["status"]=="hypothesis"),
                answerable_abstain=int(bool(labels) and o["status"]=="abstain"))
            totals.setdefault(arm,Counter()).update(m)
            scores[arm] = m
        if visible:
            for a in ARMS:
                for x,y in (("premise","rank"),("rank","shared"),("premise","shared")):
                    for m in ("complete","literal"):
                        paired.setdefault(a+"/"+x+"-"+y+"/"+m,[]).append(
                            scores[a+"_"+x][m]-scores[a+"_"+y][m])
            for policy in POLICIES:
                for m in ("complete","literal"):
                    paired.setdefault("role-bm25/"+policy+"/"+m,[]).append(
                        scores["role_"+policy][m]-scores["bm25_"+policy][m])
        if labels:
            for a in ARMS:
                for x,y in (("premise","rank"),("premise","shared")):
                    paired.setdefault(a+"/"+x+"-"+y+"/literal-all-answerable",[]).append(
                        scores[a+"_"+x]["literal"]-scores[a+"_"+y]["literal"])
        case = dict(case_id=r["case_id"],category=raw["question_type"],visible=visible,arms=scores)
        cases.append(case)
        print("JOINT_PREMISE_CASE",json.dumps(case,sort_keys=True))
    for arm,t in totals.items():
        ms=sorted(r["arms"][arm]["observation"]["ms"] for r in p["rows"]
                  if r["arms"][arm]["observation"]["calls"])
        t["reader_generation_p95_ms"]=ms[(95*len(ms)+99)//100-1] if ms else None
    summary = dict(schema=SCHEMA,totals=totals,
          paired={k:base.paired(v) for k,v in paired.items()},receipt_sha=digest,
          answer_accuracy=None,citation_entailment=None,model=p["model"],
          actual_calls=p["actual_calls"],actual_input=p["actual_input"],actual_output=p["actual_output"])
    dev.write_new(root/"joint-premise-sanitized-score.json",dict(summary=summary,cases=cases))
    print("JOINT_PREMISE_SUMMARY",json.dumps(summary,sort_keys=True),flush=True)


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage",choices=("self-test","run","score"))
    p.add_argument("root",type=Path,nargs="?")
    p.add_argument("--data",type=Path)
    p.add_argument("--digest")
    a=p.parse_args()
    if a.stage == "self-test":
        self_test()
        premises.self_test()
    elif a.stage == "run":
        run(a.root)
    else:
        score(a.root,a.data,a.digest)
