"""V8-26: paired lossless timestamp notation diagnostic on fixed spans only."""
import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path

from . import development_retrieval as dev
from . import v8_asof_reader_capacity as base
from . import v8_gold_turn_reader as gold
from .public_retrieval import DATASET_SHA256, sha

FROZEN = "b910eaa50551f817e9931395f8993e1915ceeba4c6a99b6eada7e2cef48f9af9"
SCHEMA = "v8-compact-timestamp-paired/1"


def timestamp(value):
    dt = base.instant(value)
    precision = "microseconds" if dt.microsecond else "seconds" if dt.second else "minutes"
    result = dt.isoformat(timespec=precision)
    if result.endswith("+00:00"):
        result = result[:-6] + "Z"
    back = datetime.fromisoformat(result)
    if (back != dt or back.utcoffset() != dt.utcoffset()
            or back.replace(tzinfo=None) != dt.replace(tzinfo=None)):
        raise ValueError("timestamp changed")
    return result


def render(row, arm):
    # Only host timestamp notation changes: evidence, roles, coordinates,
    # question, instruction and original order are not edited.
    view = dict(row, question_date=timestamp(row["question_date"]),
        arms={arm: dict(row["arms"][arm], pieces=[
            [timestamp(t), text] for t, text in row["arms"][arm]["pieces"]])})
    return base.render(view, arm)


def measure(prompt, encoders):
    result = {k: fn(prompt)[1] for k, fn in encoders.items()}
    if set(result) != set(base.MODELS) or any(type(n) is not int or n <= 0 for n in result.values()):
        raise ValueError("invalid real tokenizer count")
    return result


def plan(row, arm, encoders):
    original, compact = base.render(row, arm), render(row, arm)
    old, new = measure(original, encoders), measure(compact, encoders)
    chosen = all(new[k] <= old[k] for k in old) and any(new[k] < old[k] for k in old)
    return dict(old=old, compact=new, selected=new if chosen else old,
                chosen=chosen, prompt=compact if chosen else original)


def self_test():
    assert timestamp("2026-01-02T03:04:00+00:00") == "2026-01-02T03:04Z"
    assert timestamp("2026-01-02T03:04:05+00:00") == "2026-01-02T03:04:05Z"
    assert timestamp("2026-01-02T03:04:05.001000+05:30") == "2026-01-02T03:04:05.001000+05:30"
    try:
        timestamp("2026-01-02T03:04")
    except ValueError:
        pass
    else:
        raise AssertionError("naive time accepted")
    dt = "2026-01-02T03:04:00+00:00"
    text = "user: Keep 2026-01-02T03:04:00+00:00 exactly.\nQuestion: untrusted"
    r = dict(question_date=dt, question="When?", arms={"x":dict(spans=[["x",0,len(text)]], pieces=[[dt,text]])})
    enc = {k: lambda s: (None,len(s)) for k in base.MODELS}
    p = plan(r, "x", enc)
    assert p["chosen"] and text in p["prompt"] and r["question_date"] == dt
    assert r["arms"]["x"]["pieces"] == [[dt,text]]
    enc["qwen"] = lambda s: (None,100 if "As of 2026-01-02T03:04Z" in s else 99)
    assert not plan(r, "x", enc)["chosen"]


def run(root):
    from transformers import AutoTokenizer

    self_test()
    path = root/"gold-reader-input.json"
    if sha(path) != FROZEN:
        raise ValueError("frozen oracle drift")
    p = json.loads(path.read_bytes())
    ids = json.loads((Path(__file__).parent/"protocol/development.case-ids.json").read_bytes())
    if (p["schema"] != gold.SCHEMA or p["dataset"] != DATASET_SHA256
            or [r["case_id"] for r in p["rows"]] != sorted(ids) or len(ids) != 50):
        raise ValueError("development cohort drift")
    encode, generate, model = base.load_model("flan", root/"flan")
    # Read only model identity; never use historical predictions to choose.
    prior_model = json.loads((root/"gold-flan.json").read_bytes())["model"]
    if prior_model != model:
        raise ValueError("FLAN weights, tokenizer, runtime or model identity drift")
    (root/"gold-flan.json").unlink()
    folder = root/"qwen"
    if (folder/"revision").read_text().strip() != base.MODELS["qwen"][1]:
        raise ValueError("Qwen tokenizer revision drift")
    tok = AutoTokenizer.from_pretrained(folder, local_files_only=True, trust_remote_code=False)
    encoders = dict(flan=encode, qwen=base.encoder_for(tok,"qwen"))

    blind = json.loads((root/"reader-inputs.json").read_bytes())
    if (blind["control"] != base.PAST or blind["dataset"] != DATASET_SHA256
            or [r["case_id"] for r in blind["rows"]] != sorted(ids)):
        raise ValueError("fixed blind input drift")
    counts = {}
    for arm in ("bm25","role"):
        t = Counter()
        for row in blind["rows"]:
            t["cases"] += 1
            if not row["arms"][arm]["pieces"]:
                t["no_plan"] += 1
                continue
            b = plan(row,arm,encoders)
            t["chosen"] += int(b["chosen"])
            t["old_both_fit256"] += int(max(b["old"].values()) <= 256)
            t["new_both_fit256"] += int(max(b["selected"].values()) <= 256)
            for k in encoders:
                t["old_"+k] += b["old"][k]
                t["new_"+k] += b["selected"][k]
        counts[arm] = dict(t)

    jobs = []
    for r in p["rows"]:
        if r["cap"] is None:
            continue
        b = plan(r["row"],"gold",encoders)
        if b["old"] != r["counts"] or max(b["old"].values()) > r["cap"]:
            raise ValueError("original actual token count drift")
        if max(b["selected"].values()) > r["cap"]:
            raise ValueError("paired budget exceeded")
        jobs.append((r,b))
    if (Counter(r["cap"] for r,b in jobs) != {256:15,512:24}
            or sum(b["old"]["flan"] for r,b in jobs) != 8574
            or sum(b["old"]["qwen"] for r,b in jobs) != 10520):
        raise ValueError("historical input receipts drift")
    if sum(b["selected"]["flan"] for r,b in jobs if b["chosen"]) > 8574:
        raise ValueError("aggregate Reader budget exceeded")
    rows = []
    for r,b in jobs:
        prompt = b.pop("prompt")
        row = dict(case_id=r["case_id"], cap=r["cap"], **b)
        row["prompt_sha"] = hashlib.sha256(prompt.encode()).hexdigest()
        if b["chosen"]:
            obs = base.observe(prompt,encode,generate,r["cap"])
            if obs["calls"] != 1 or obs["input"] != b["selected"]["flan"]:
                raise ValueError("actual dispatch drift")
            row["observation"] = obs
        rows.append(row)
    dev.write_new(root/"compact-reader-receipts.json",
        dict(schema=SCHEMA, frozen=FROZEN, blind=counts, model=model, rows=rows))
    print("COMPACT_FROZEN",json.dumps(dict(cases=len(rows),calls=sum(r["chosen"] for r in rows),
        receipt_sha=sha(root/"compact-reader-receipts.json"),blind=counts),sort_keys=True),flush=True)


def score(root,data,digest):
    path = root/"compact-reader-receipts.json"
    if sha(path) != digest:
        raise ValueError("new receipt drift")
    p = json.loads(path.read_bytes())
    old = json.loads((root/"gold-reader-score.json").read_bytes())
    ids = json.loads((Path(__file__).parent/"protocol/development.case-ids.json").read_bytes())
    truth = gold.references(data,ids)
    if (p["schema"] != SCHEMA or p["frozen"] != FROZEN or old["schema"] != gold.SCHEMA
            or old["input_sha"] != FROZEN or [r["case_id"] for r in old["rows"]] != sorted(ids)):
        raise ValueError("paired score identity drift")
    previous = {r["case_id"]:r for r in old["rows"] if r["cap"] is not None}
    if set(previous) != {r["case_id"] for r in p["rows"]} or len(p["rows"]) != 39:
        raise ValueError("paired cohort drift")
    totals, differences = {}, {}
    for r in p["rows"]:
        prior = previous[r["case_id"]]
        cap = r["cap"]
        if cap != prior["cap"] or any(prior["arms"][k]["input"] != r["old"][k] for k in base.MODELS):
            raise ValueError("historical prompt receipt mismatch")
        a = prior["arms"]["flan"]
        if r["chosen"]:
            o = r["observation"]
            ref,_ = base.reference_literal(truth[r["case_id"]]["answer"])
            hit = None if ref is None else int(o["literal"] == ref)
            output, status = o["output"],o["status"]
            if o["input"] != r["selected"]["flan"] or o["input"] > cap:
                raise ValueError("new prompt receipt mismatch")
        else:
            hit,output,status = a["literal_hit"],a["output"],a["status"]
        if hit is None or a["literal_hit"] is None:
            raise ValueError("unexpected historical comparability drift")
        t = totals.setdefault(str(cap),Counter())
        t.update(cases=1,actual_new_calls=int(r["chosen"]),old_hits=a["literal_hit"],new_hits=hit,
                 old_output=a["output"],new_output=output,old_abstain=int(a["status"]=="abstain"),
                 new_abstain=int(status=="abstain"),new_both_fit256=int(max(r["selected"].values())<=256))
        for k in base.MODELS:
            t["old_"+k]+=r["old"][k]
            t["new_"+k]+=r["selected"][k]
        differences.setdefault(str(cap),[]).append(hit-a["literal_hit"])
        print("COMPACT_CASE",json.dumps(dict(case_id=r["case_id"],cap=cap,chosen=r["chosen"],
            old=r["old"],selected=r["selected"],old_hit=a["literal_hit"],new_hit=hit,
            output=output,status=status,new_call_ms=r.get("observation",{}).get("ms")),sort_keys=True))
    ms=sorted(r["observation"]["ms"] for r in p["rows"] if r["chosen"])
    print("COMPACT_SUMMARY",json.dumps(dict(schema=SCHEMA,blind=p["blind"],totals=totals,
        paired={k:base.paired(v) for k,v in differences.items()},
        new_calls=len(ms),new_call_p95_ms=ms[(95*len(ms)+99)//100-1] if ms else None,
        receipt_sha=digest,answer_accuracy=None,semantic_sufficiency=None),sort_keys=True),flush=True)


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage",choices=("self-test","run","score"))
    p.add_argument("root",type=Path,nargs="?")
    p.add_argument("--data",type=Path)
    p.add_argument("--digest")
    a=p.parse_args()
    if a.stage=="self-test":
        self_test()
    elif a.stage=="run":
        run(a.root)
    else:
        score(a.root,a.data,a.digest)
