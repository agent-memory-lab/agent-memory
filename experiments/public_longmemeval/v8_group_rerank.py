"""V8-26 development-only budget-feasible GROUP cross-encoder selection.

Compare complete source groups, not isolated turn relevance. Existing exact
Qwen Reader, candidate identity, time boundary and delivery guard stay fixed.
Do not replace dependency-sensitive plans. No labels before freeze. No
production policy switch; relevance is not proof of answer sufficiency.
"""
import asyncio
from collections import Counter
import hashlib
from itertools import combinations
import json
from math import ceil, isfinite
from pathlib import Path
import sys
import tempfile
from time import perf_counter

from agent_memory.retrieval.evidence import SourceEvidence
from agent_memory.retrieval.joint_packing import requires_context
from . import v8_qwen_native_budget as native

multi, src, plan = native.multi, native.src, native.plan
CAP = multi.CAP
RANKER = "role_aware"
REV = "fbf9045f293a58fa68636213c5e0cb8a2de5d45e"
WEIGHT = "821d1aa69520101d6e0737f78a042ae25b19e5cb9160701909d10434f4aeb0ae"
MAX_GROUPS = 93
MAX_PAIRS = 50 * MAX_GROUPS
MAX_RERANK_INPUT = MAX_PAIRS * 512
MAX_READER_CALLS = 100
SCHEMA = "v8-group-rerank/1"


def groups(ordered, required, allowed):
    if len(ordered) != len(set(ordered)) or len(ordered) > 8:
        raise ValueError("unexpected candidate count")
    if not required <= allowed <= set(ordered):
        raise ValueError("invalid dependency set")
    return [g for n in range(1, min(3, len(ordered)) + 1)
            for g in combinations(ordered, n)
            if required <= set(g) <= allowed]


def choose(scores, costs, baseline):
    if not scores or len(scores) != len(costs) or not all(isfinite(x) for x in scores):
        raise ValueError("invalid group scores")
    best = max(range(len(scores)), key=lambda i: (scores[i], -costs[i], -i))
    if baseline is not None:
        return best if scores[best] > scores[baseline] + 1e-6 else baseline
    # Fixed experimental gate, not a calibrated probability or truth claim.
    return best if scores[best] > 0 else None


def self_test():
    assert len(groups(list(range(8)), set(), set(range(8)))) == 92
    assert groups([1, 2, 3], {1}, {1, 3}) == [(1,), (1, 3)]
    assert groups([1, 2, 3, 4], {1, 2, 3, 4}, {1, 2, 3, 4}) == []
    assert choose([2., 2., 1.], [250, 150, 100], 0) == 0
    assert choose([2., 3., 1.], [250, 150, 100], 0) == 1
    assert choose([-2., -1.], [150, 100], None) is None
    assert choose([2., 2.], [150, 100], None) == 1


def load_reranker(root):
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer
    if (root / "revision").read_text().strip() != REV:
        raise ValueError("reranker revision drift")
    pins = {}
    for p in sorted(root.iterdir()):
        if p.is_file():
            with p.open("rb") as f:
                pins[p.name] = hashlib.file_digest(f, "sha256").hexdigest()
    if pins.get("model.safetensors") != WEIGHT:
        raise ValueError("reranker weight drift")
    torch.set_num_threads(4)
    tok = AutoTokenizer.from_pretrained(root, local_files_only=True, trust_remote_code=False)
    model = AutoModelForSequenceClassification.from_pretrained(
        root, local_files_only=True, trust_remote_code=False, use_safetensors=True).eval()
    if model.config.num_labels != 1:
        raise ValueError("expected scalar cross encoder")
    usage = Counter()

    def score(question, documents):
        if not documents or len(documents) > MAX_GROUPS:
            raise ValueError("invalid group batch")
        encoded = tok([question]*len(documents), documents, truncation=False,
                      padding=False, add_special_tokens=True)
        lengths = [len(t) for t in encoded["input_ids"]]
        valid = [i for i,n in enumerate(lengths) if 0 < n <= 512]
        result = [None] * len(documents)
        if usage["pairs"] + len(valid) > MAX_PAIRS or usage["input"] + sum(lengths[i] for i in valid) > MAX_RERANK_INPUT:
            raise ValueError("rerank allowance exceeded")
        for start in range(0, len(valid), 8):
            idx = valid[start:start+8]
            inputs = tok.pad({k: [v[i] for i in idx] for k,v in encoded.items()},
                             padding=True, return_tensors="pt")
            if int(inputs["attention_mask"].sum()) != sum(lengths[i] for i in idx):
                raise ValueError("reranker token drift")
            with torch.inference_mode():
                out = model(**inputs).logits.flatten().tolist()
            if len(out) != len(idx) or not all(isfinite(v) for v in out):
                raise ValueError("reranker logits drift")
            for i,v in zip(idx,out,strict=True):
                result[i] = v
            usage.update(pairs=len(idx), forward_batches=1,
                         input=sum(lengths[i] for i in idx),
                         padded_input=int(inputs["input_ids"].numel()))
        usage["over_budget"] += len(documents)-len(valid)
        return result

    return score, usage, pins


def evidence_text(packet):
    payload = json.loads(packet.prompt)
    return "\n\n".join(x["text"] for x in payload["evidence"])


async def select(memory, question, plans, bundle, diagnostics, count, planner, rank):
    original = plans["joint_rescue"]
    stats = dict(branch=diagnostics.get("branch"), groups=0, feasible=0, scored=0,
                 changed=False, select_ms=0.0, status="unchanged")
    # Keep the whole original plan on ambiguity/update paths. A relevance
    # ranker cannot establish that an amendment is unnecessary.
    if stats["branch"] != "ordinary_fill":
        stats["status"] = "protected_branch"
        return original, stats
    started = perf_counter()
    ordered = sorted(bundle.relevant_memories, key=lambda m:(m.occurred_at,m.id))
    refs = {m.id:SourceEvidence.from_quote(m.id,m.text) for m in ordered}
    contextual = {m.id for m in ordered if requires_context(m.text)}
    previous_ids = {r.source_id for r in original.citations}
    required = contextual & previous_ids
    allowed = set(refs) - (contextual - previous_ids)
    # A retained dependent source is only expanded to its whole original
    # text, never shortened; excluded contextual sources are not proposed.
    variants = []
    baseline = None
    if original.citations:
        variants.append(original)
        baseline = 0
    seen = {tuple(original.citations)} if baseline is not None else set()
    for group in groups([m.id for m in ordered],required,allowed):
        stats["groups"] += 1
        g = tuple(refs[k] for k in group)
        packet = plan.minimum_evidence(bundle,question,((g,),),
                     count_input=count,input_budget=CAP,item_limit=src.DEPTH)
        if packet.status != "covered" or tuple(packet.citations) in seen:
            continue
        if not 0 < packet.input_tokens <= CAP:
            raise ValueError("group exact budget drift")
        if not required <= {r.source_id for r in packet.citations}:
            raise ValueError("protected source lost")
        seen.add(tuple(packet.citations))
        variants.append(packet)
    stats["feasible"] = len(variants) - int(baseline is not None)
    if not stats["feasible"]:
        stats["status"] = "no_feasible_alternative"
    else:
        logits = rank(question,[evidence_text(p) for p in variants])
        if len(logits) != len(variants):
            raise ValueError("score count drift")
        valid = [i for i,s in enumerate(logits) if s is not None]
        stats["scored"] = len(valid)
        if valid and (baseline is None or baseline in valid):
            selected = choose([logits[i] for i in valid],
                              [variants[i].input_tokens for i in valid],
                              valid.index(baseline) if baseline is not None else None)
            if selected is not None and valid[selected] != baseline:
                proposed = variants[valid[selected]]
                g = tuple(proposed.citations)
                actual = await memory.prepare_evidence(question,((g,),),
                          reader=planner,input_budget=CAP,item_limit=src.DEPTH)
                if actual != proposed:
                    raise ValueError("SDK/guarded plan drift")
                stats.update(changed=True,status="group_proposal")
                original = actual
            else:
                stats["status"] = "no_ranker_gain"
        else:
            stats["status"] = "ranker_input_over_budget"
    stats["select_ms"] = round(1000*(perf_counter()-started),3)
    return original, stats


async def freeze(root, digest):
    trace,blind=root/"envelope-trace.json",root/"blind.json"
    frozen=json.loads(trace.read_bytes())
    if (src.sha(trace)!=digest or frozen["blind_sha256"]!=src.sha(blind)
            or frozen["data_sha256"]!=src.DATASET_SHA256 or frozen["schema"]!=plan.SCHEMA
            or frozen["budget"]!=CAP or frozen["model_calls"]!=0
            or len(frozen["rows"])!=50 or {x["case_id"] for x in frozen["rows"]}!=plan.development_ids()):
        raise ValueError("blind input drift")
    count,predict,reader_usage=multi.load(root/"qwen35")
    rank,rank_usage,pins=load_reranker(root/"reranker")
    runtime,planner=native.bind(count)
    read=multi.runner(count,predict)
    rows={}
    async def observe(memory,question,plans,bundle,diagnostics,counter,planner,read):
        old=plans["joint_rescue"]
        new,stats=await select(memory,question,plans,bundle,diagnostics,counter,planner,rank)
        arms={}
        for name,packet in (("native",old),("group",new)):
            if name=="group" and packet==old:
                arms[name]=arms["native"]
            elif not packet.citations:
                arms[name]=dict(status="no_plan",calls=0,spans=[],tokens=0)
            else:
                if packet.input_tokens!=count(multi.MultiReader.render(packet.prompt)) or not 0<packet.input_tokens<=CAP:
                    raise ValueError("Qwen exact budget drift")
                if reader_usage["calls"]>=MAX_READER_CALLS:
                    raise ValueError("Reader allowance exceeded")
                rec=await read(memory,question,packet.citations,packet.prompt)
                if rec["calls"]!=1 or rec["input"]!=packet.input_tokens:
                    raise ValueError("Reader dispatch drift")
                arms[name]=dict(**rec,spans=src.coordinates(packet.citations),tokens=packet.input_tokens)
        return dict(arms=arms,selection=stats)
    with tempfile.TemporaryDirectory() as tmp:
        for i,(raw,f) in enumerate(zip(json.loads(blind.read_bytes())["rows"],frozen["rows"],strict=True)):
            q,c=raw["query"],raw["corpus"]
            if set(q)!={"question","case_id","question_date"} or q["case_id"]!=f["case_id"]:
                raise ValueError("query drift")
            c=plan.visible(q,c,{s["source_id"]:s["occurred_at"] for s in c["sessions"]})
            rec=await native.replan(Path(tmp)/f"{i}.db",q,c,RANKER,f["rankers"][RANKER],
                                    planner,count,read,on_plans=observe)
            if "arms" not in rec:
                if rec["envelope"]["status"]!="unsafe_input":
                    raise ValueError("unexpected skip")
                rec=dict(arms={k:dict(status="unsafe_input",calls=0,spans=[],tokens=0)
                               for k in ("native","group")},
                         selection=dict(status="unsafe_input",changed=False,select_ms=0.0))
            rows[q["case_id"]]=rec
            if runtime.receipts:
                raise ValueError("planner called model")
            print("GROUP_FREEZE",i+1,"reader_calls",reader_usage["calls"],
                  "rerank_pairs",rank_usage["pairs"],flush=True)
    src.dev.write_new(root/"group.json",dict(schema=SCHEMA,trace=digest,model=multi.REV,
                       reranker=REV,reranker_files=pins,reader_usage=dict(reader_usage),
                       rerank_usage=dict(rank_usage),rows=rows))


def score(root,digest,data):
    path=root/"group.json"
    trace=json.loads(path.read_bytes())
    expected=plan.development_ids()
    if (src.sha(path)!=digest or trace["trace"]!=src.sha(root/"envelope-trace.json")
            or src.sha(data)!=src.DATASET_SHA256 or trace["schema"]!=SCHEMA
            or trace["model"]!=multi.REV or trace["reranker"]!=REV
            or trace["reranker_files"]["model.safetensors"]!=WEIGHT
            or set(trace["rows"])!=expected):
        raise ValueError("score identity drift")
    truth={key:r for r in json.loads(data.read_bytes())
           if (key:="case-"+src.stable(r["question_id"])[:24]) in expected}
    if set(truth)!=expected:
        raise ValueError("score cohort drift")
    totals={k:Counter() for k in ("native","group")}
    timings={k:[] for k in totals}
    selected=Counter()
    diffs={k:[] for k in ("exact","complete","full_cite","false_return")}
    selector_ms=[]
    for cid in sorted(expected):
        raw=truth[cid]
        gold={} if "_abs" in raw["question_id"] else src.labels(raw)
        ref=src.literal_digest(raw["answer"]) if gold else None
        row=trace["rows"][cid]
        selected[row["selection"]["status"]]+=1
        selector_ms.append(row["selection"]["select_ms"])
        per={}
        for name,rec in row["arms"].items():
            cov=src.coverage(rec["spans"],gold)
            cite=src.coverage(rec.get("declared",[]),gold)["all_full"]
            m=native.h.metrics(rec,gold,ref,cov["all_full"])
            m.update(full_turns=cov["full_turns"],full_cite=cite,
                     abstain=int(rec["status"]=="explicit_abstain"))
            totals[name].update(m)
            if rec["calls"]:
                timings[name].append(rec["ms"])
            per[name]=m
        for field in diffs:
            if (bool(ref) if field=="exact" else bool(gold) if field!="false_return" else not gold):
                diffs[field].append(per["group"][field]-per["native"][field])
        print("GROUP_CASE",json.dumps(dict(case_id=cid,answerable=bool(gold),comparable=bool(ref),
                    arms=per,selection=row["selection"]),sort_keys=True),flush=True)
    if len(diffs["exact"])!=39 or len(diffs["complete"])!=44 or len(diffs["false_return"])!=6:
        raise ValueError("denominator drift")
    comparisons={k:dict(n=len(v),gain=v.count(1),loss=v.count(-1),
                       delta_pp=100*sum(v)/len(v),ci95_pp=multi.interval(v))
                 for k,v in diffs.items()}
    for k,t in timings.items():
        if t:
            totals[k]["reader_p95_ms"]=sorted(t)[ceil(.95*len(t))-1]
    print("GROUP_RESULT",json.dumps(dict(schema=SCHEMA,qa_accuracy=None,
          scope="blind development, role-aware fixed pool; literal and source coverage only",
          frozen=digest,totals=totals,comparisons=comparisons,selection=selected,
          selector_p95_ms=sorted(selector_ms)[ceil(.95*len(selector_ms))-1],
          reader_usage=trace["reader_usage"],rerank_usage=trace["rerank_usage"],
          reranker_files=trace["reranker_files"]),sort_keys=True),flush=True)


if __name__=="__main__":
    if sys.argv[1:]==["self-test"]:
        self_test()
    elif sys.argv[1]=="freeze":
        self_test()
        asyncio.run(freeze(Path(sys.argv[2]),sys.argv[3]))
    elif sys.argv[1]=="score":
        score(Path(sys.argv[2]),sys.argv[3],Path(sys.argv[4]))
    else:
        raise ValueError("unknown operation")
