"""Development-only 7B Reader diagnostic on the already frozen Gold-turn inputs.

Compare the same 39 eligible requests to their previous 3B and FLAN receipts.
No retrieval policy, no holdout scoring, no benchmark text in exported receipts.
A tokenizer mismatch aborts rather than silently changing the shared input.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
from time import perf_counter

from . import development_retrieval as dev
from . import v8_asof_reader_capacity as base
from . import v8_gold_turn_reader as gold
from .public_retrieval import DATASET_SHA256, sha

MODEL = "Qwen/Qwen2.5-7B-Instruct-GGUF"
REV = "bb5d59e06d9551d752d08b292a50eb208b07ab1f"
WEIGHTS = {
    "qwen2.5-7b-instruct-q4_k_m-00001-of-00002.gguf": "dfce12e3862a5283ccfb88221b48480e58745165de856439950d0f22590580db",
    "qwen2.5-7b-instruct-q4_k_m-00002-of-00002.gguf": "539cf93f78e887edea1c04e2d7d8cdaca9d01dae9c9025bcb8accbe29df3d72a",
}
FROZEN = "b910eaa50551f817e9931395f8993e1915ceeba4c6a99b6eada7e2cef48f9af9"
SCHEMA = "v8-gold-turn-reader-7b-diagnostic/1"
BUDGET_COUNTS = {256: 15, 512: 24}


def check_plan(p):
    if (p["schema"] != gold.SCHEMA or p["dataset"] != DATASET_SHA256
            or len(p["rows"]) != 50 or len({r["case_id"] for r in p["rows"]}) != 50
            or Counter(r["cap"] for r in p["rows"] if r["cap"] is not None) != BUDGET_COUNTS):
        raise ValueError("oracle cohort drift")


def identical_tokens(hf, gguf, prompt, expected, cap):
    rendered = hf.apply_chat_template([{"role": "user", "content": prompt}],
                                      tokenize=False, add_generation_prompt=True)
    hf_ids = hf.apply_chat_template([{"role": "user", "content": prompt}],
                                    tokenize=True, add_generation_prompt=True)
    gguf_ids = gguf.tokenize(rendered.encode(), add_bos=False, special=True)
    if list(hf_ids) != gguf_ids or len(gguf_ids) != expected or not 0 < expected <= cap:
        raise ValueError("same-prompt token identity or capacity drift")
    return gguf_ids


def self_test():
    class HF:
        def apply_chat_template(self, messages, *, tokenize, add_generation_prompt):
            assert add_generation_prompt and messages == [{"role": "user", "content": "q"}]
            return [1, 2, 3] if tokenize else "p"
    class GGUF:
        def tokenize(self, b, *, add_bos, special):
            assert b == b"p" and not add_bos and special
            return [1, 2, 3]
    assert identical_tokens(HF(), GGUF(), "q", 3, 256) == [1, 2, 3]
    for expected, cap in ((2,256),(3,2)):
        try:
            identical_tokens(HF(), GGUF(), "q", expected, cap)
        except ValueError:
            pass
        else:
            raise AssertionError("incorrect token receipt accepted")


def run(root):
    import llama_cpp
    from transformers import AutoTokenizer

    self_test()
    path = root / "gold-reader-input.json"
    if sha(path) != FROZEN:
        raise ValueError("frozen oracle input drift")
    p = json.loads(path.read_bytes())
    check_plan(p)
    folder = root / "qwen7"
    if (folder / "revision").read_text().strip() != REV:
        raise ValueError("7B revision drift")
    for f, digest in WEIGHTS.items():
        if sha(folder / f) != digest:
            raise ValueError("7B weight drift")
    if (root/"qwen"/"revision").read_text().strip() != base.MODELS["qwen"][1]:
        raise ValueError("3B tokenizer revision drift")
    tok = AutoTokenizer.from_pretrained(root/"qwen", local_files_only=True, trust_remote_code=False)
    model = llama_cpp.Llama(model_path=str(folder/next(iter(WEIGHTS))),
        n_ctx=640, n_batch=128, n_ubatch=128, n_threads=2, n_threads_batch=2,
        n_gpu_layers=0, verbose=False, seed=20261220)
    if model.metadata.get("general.architecture") != "qwen2":
        raise ValueError("7B architecture drift")
    jobs = {}
    for r in p["rows"]:
        if r["cap"] is not None:
            jobs[r["case_id"]] = identical_tokens(tok, model,
                base.render(r["row"], "gold"), r["counts"]["qwen"], r["cap"])
    if len(jobs) != 39 or sum(len(ids) for ids in jobs.values()) != 10520:
        raise ValueError("old 3B aggregate input receipt mismatch")
    print("GOLD7_PREFLIGHT", json.dumps(dict(input_sha=FROZEN, calls=len(jobs),
        input=sum(map(len,jobs.values())), identical_3b_token_ids=True,
        output_limit=base.OUTPUT, revision=REV),sort_keys=True),flush=True)
    rows = []
    for r in p["rows"]:
        rec = dict(case_id=r["case_id"], cap=r["cap"], reason=r["reason"])
        if r["cap"] is not None:
            ids = jobs[r["case_id"]]
            model.reset()
            start = perf_counter()
            out = model.create_completion(prompt=ids, max_tokens=base.OUTPUT,
                temperature=0, top_p=1.0, seed=20261220,
                stop=["<|im_end|>", "<|endoftext|>"])
            elapsed = round(1000*(perf_counter()-start),3)
            usage = out["usage"]
            choice = out["choices"][0]
            text = choice["text"]
            n = usage["completion_tokens"]
            if (usage["prompt_tokens"] != len(ids) or type(n) is not int
                    or not 0 <= n <= base.OUTPUT or not isinstance(text,str)):
                raise ValueError("7B generation receipt drift")
            status = "empty" if not text.strip() else (
                "abstain" if text.strip().casefold()=="abstain" else "hypothesis")
            rec["observation"] = dict(calls=1, input=len(ids), output=n,
                status=status, literal=base.literal(text) if status=="hypothesis" else None,
                finish=choice["finish_reason"], ms=elapsed)
        rows.append(rec)
        if len(rows)%10==0:
            print("GOLD7_PROGRESS",len(rows),flush=True)
    dev.write_new(root/"gold-7b.json",dict(schema=SCHEMA,input_sha=FROZEN,rows=rows,
        model=dict(model=MODEL, revision=REV, weights=WEIGHTS,
                   llama_cpp=llama_cpp.__version__, threads=2)))


def score(root,data):
    old = json.loads((root/"gold-reader-score.json").read_bytes())
    new = json.loads((root/"gold-7b.json").read_bytes())
    if (old["schema"] != gold.SCHEMA or new["schema"] != SCHEMA
            or old["input_sha"] != FROZEN or new["input_sha"] != FROZEN
            or new["model"]["revision"] != REV or new["model"]["weights"] != WEIGHTS
            or len(old["rows"]) != 50 or len(new["rows"]) != 50):
        raise ValueError("frozen score identity drift")
    ids=json.loads((Path(__file__).parent/"protocol/development.case-ids.json").read_bytes())
    truth=gold.references(data,ids)
    if [r["case_id"] for r in old["rows"]] != sorted(ids):
        raise ValueError("old cohort drift")
    results,totals=[],{}
    for a,b in zip(old["rows"],new["rows"],strict=True):
        if any(a[k]!=b[k] for k in ("case_id","cap","reason")):
            raise ValueError("paired cohort drift")
        row=dict(a)
        row["arms"]=dict(a["arms"])
        if b["cap"] is not None:
            obs=b["observation"]
            if (obs["calls"]!=1 or obs["input"]!=a["arms"]["qwen"]["input"]
                    or obs["input"]>b["cap"] or not 0<=obs["output"]<=base.OUTPUT):
                raise ValueError("actual input or output budget drift")
            ref,kind=base.reference_literal(truth[b["case_id"]]["answer"])
            hit=None if ref is None else int(obs["literal"]==ref)
            row["arms"]["qwen7"]=dict(literal_hit=hit,reference_kind=kind,
                status=obs["status"],input=obs["input"],output=obs["output"],
                ms=obs["ms"],finish=obs["finish"])
            t=totals.setdefault(str(b["cap"]),Counter())
            t["calls"]+=1
            t["comparable"]+=int(hit is not None)
            t["literal_hits"]+=hit or 0
            t["input"]+=obs["input"]
            t["output"]+=obs["output"]
            t["abstain"]+=int(obs["status"]=="abstain")
            t["length_finish"]+=int(obs["finish"]=="length")
        results.append(row)
    paired={}
    for cap in gold.BUDGETS:
        for reader in ("flan","qwen"):
            paired[f"qwen7_vs_{reader}/{cap}"]=base.paired([
                r["arms"]["qwen7"]["literal_hit"]-r["arms"][reader]["literal_hit"]
                for r in results if r["cap"]==cap
                and all(r["arms"][x]["literal_hit"] is not None for x in ("qwen7",reader))])
    summary=dict(schema=SCHEMA,input_sha=FROZEN,old_score_sha=sha(root/"gold-reader-score.json"),
        new_receipts_sha=sha(root/"gold-7b.json"),model=new["model"],
        totals=totals,paired=paired,answer_accuracy=None,semantic_sufficiency=None,rows=results)
    dev.write_new(root/"gold-7b-score.json",summary)
    print("GOLD7_SUMMARY",json.dumps({k:v for k,v in summary.items() if k!="rows"},sort_keys=True))
    for row in results:
        print("GOLD7_CASE",json.dumps(row,sort_keys=True))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage",choices=("self-test","run","score"))
    p.add_argument("root",type=Path,nargs="?")
    p.add_argument("--data",type=Path)
    a=p.parse_args()
    if a.stage=="self-test":
        self_test()
    elif a.stage=="run":
        run(a.root)
    else:
        score(a.root,a.data)
