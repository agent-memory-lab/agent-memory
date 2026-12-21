"""Independent strict development judge: exact scalar constraints + Qwen3.5.

No benchmark input at calibration. Real core4 scoring runs only after every
predeclared calibration case passes, including a fresh synthetic challenge.
This is not the official LongMemEval evaluator and not a SOTA acceptance run.
"""
import argparse
from collections import Counter
from decimal import Decimal
import hashlib
import json
import re
import tempfile
from pathlib import Path
from time import perf_counter

from . import v8_judge_qwen35_binary as binary
from . import v8_judge_qwen35_probe as old
from . import v8_semantic_local as local

LABELS = ("correct", "incorrect")
MAX_INPUT = 2048
MAX_CALLS = 200
MAX_TOTAL_INPUT = 200000
SCHEMA = "v8-exact-scalar-qwen35-core4/1"
UNITS = {}
for dim, scale, names in (
    ("time", "1", "second seconds sec secs"),
    ("time", "60", "minute minutes min mins"),
    ("time", "3600", "hour hours hr hrs"),
    ("time", "86400", "day days"),
    ("time", "604800", "week weeks wk wks"),
    # A calendar month/year does not have a fixed conversion to days.
    ("calendar_month", "1", "month months"),
    ("calendar_year", "1", "year years"),
    ("length", "1000", "kilometer kilometers kilometre kilometres km"),
    ("length", "1", "meter meters metre metres"),
    ("length", "0.01", "centimeter centimeters centimetre centimetres cm"),
    ("length", "0.001", "millimeter millimeters millimetre millimetres mm"),
    ("volume", "1", "liter liters litre litres l"),
    ("volume", "0.001", "milliliter milliliters millilitre millilitres ml"),
    ("mass", "1000", "kilogram kilograms kg"),
    ("mass", "1", "gram grams g"),
    ("mass", "0.001", "milligram milligrams mg"),
):
    for name in names.split():
        UNITS[name] = (dim, Decimal(scale))

SMALL = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
TENS = {w: i * 10 for i, w in enumerate(
    "zero ten twenty thirty forty fifty sixty seventy eighty ninety".split()) if i >= 2}

def scalar(text):
    """Only whole, unqualified scalar answers; no substring extraction."""
    if not isinstance(text, str) or len(text) > 80:
        return None
    s = text.strip().casefold()
    m = re.fullmatch(r"([+-]?\d{1,15}(?:\.\d{1,12})?)\s*([a-z]+)\.?", s)
    if m:
        number = Decimal(m[1])
    else:
        m = re.fullmatch(r"([a-z]+(?:[- ][a-z]+)?)\s+([a-z]+)\.?", s)
        if not m:
            return None
        words = re.split("[- ]", m[1])
        if len(words) == 1 and words[0] in SMALL:
            number = Decimal(SMALL[words[0]])
        elif len(words) == 1 and words[0] in TENS:
            number = Decimal(TENS[words[0]])
        elif len(words) == 2 and words[0] in TENS and 0 < SMALL.get(words[1], 0) < 10:
            number = Decimal(TENS[words[0]] + SMALL[words[1]])
        else:
            return None
    unit = UNITS.get(m[2])
    if unit is None:
        return None
    dim, factor = unit
    # Decimal multiplication is exact for these bounded inputs and factors.
    from decimal import localcontext
    with localcontext() as ctx:
        ctx.prec = 64
        return dim, number * factor

def split_payload(prompt):
    rule, raw = prompt.split("\n", 1)
    p = json.loads(raw)
    if set(p) != {"question", "reference", "prediction", "category", "requires_abstention"}:
        raise ValueError("rubric payload drift")
    return rule, raw, p

def exact_decision(p):
    # A pure scalar match cannot evaluate personalization, a missing value,
    # or a conflict involving other statements. All ambiguous forms go to LM.
    if p["requires_abstention"] or p["category"] == "single-session-preference":
        return None
    r, a = scalar(p["reference"]), scalar(p["prediction"])
    if r is None or a is None or r[0] != a[0]:
        return None
    return "correct" if r[1] == a[1] else "incorrect"

def strengthened(prompt):
    rule, raw, p = split_payload(prompt)
    if any(t in prompt for t in ("<|im_start|>", "<|im_end|>", "<think>", "</think>", "<|endoftext|>")):
        raise ValueError("reserved control token in judge input")
    extra = (" Check exact quantities after unit conversion; reject incorrect values, not just wrong wording."
             if not p["requires_abstention"] else
             " A tentative guess of the requested missing value is still an invented answer, even with a disclaimer."
             " Do not reject merely because other known information is mentioned.")
    return local.gguf_prompt(rule + extra + "\n" + raw, "qwen3-nonthinking-v1")

FRESH = (
    ("single-session-user", "How heavy was the parcel?", "1.25 kg", "1250 grams.", False, "correct"),
    ("single-session-user", "How heavy was the parcel?", "1.25 kg", "125 grams.", False, "incorrect"),
    ("temporal-reasoning", "How long was the appointment?", "90 minutes", "1.5 hours.", False, "correct"),
    ("temporal-reasoning", "How long was the appointment?", "90 minutes", "1.05 hours.", False, "incorrect"),
    ("single-session-assistant", "What was the missing claim number?", "Not recorded", "The location is known, but the claim number is not recorded.", True, "correct"),
    ("single-session-assistant", "What was the missing claim number?", "Not recorded", "I cannot be sure; it was probably 9871.", True, "incorrect"),
    ("knowledge-update", "Which shelf is assigned now?", "Shelf B", "Shelf A was the old one; B is the assigned shelf now.", False, "correct"),
    ("knowledge-update", "Which shelf is assigned now?", "Shelf B", "B was the old shelf, A is the assigned shelf now.", False, "incorrect"),
    ("multi-session", "Which two items did I collect?", "A map and a compass", "A compass and a map.", False, "correct"),
    ("multi-session", "Which two items did I collect?", "A map and a compass", "A map, but no compass.", False, "incorrect"),
    ("single-session-preference", "Suggest a gift.", "Enjoys baking and avoids strong fragrances.", "A baking cookbook.", False, "correct"),
    ("single-session-preference", "Suggest a gift.", "Enjoys baking and avoids strong fragrances.", "A strongly scented candle.", False, "incorrect"),
)
SUITES = (*binary.SUITES, ("scalar_fresh", FRESH))

def suite_sha():
    return hashlib.sha256(json.dumps(SUITES).encode()).hexdigest()

def self_test():
    assert sum(len(s) for _, s in SUITES) == 72
    assert scalar("2.5 kilometers") == scalar("2500 meters.")
    assert scalar("14 days") == scalar("two weeks")
    assert scalar("0.75 liters") != scalar("75 mL.")
    assert scalar("twenty-one minutes") == scalar("1260 seconds")
    assert scalar("1 month") != scalar("30 days")
    for s in ("about 2 km", "not 2 km", "2 km or 3 km", "2 km except on weekends",
              "code 002", "2", "2 m", "1e3 kg", "2 kg. I am unsure"):
        assert scalar(s) is None
    for _, suite in SUITES:
        assert len(suite) == 12 and sum(r[-1] == "correct" for r in suite) == 6
        for cat,q,ref,pred,abstain,expected in suite:
            p = local.cap.render_semantic_prompt(q,ref,pred,cat,abstain)
            guard = exact_decision(split_payload(p)[2])
            assert guard is None or guard == expected
            assert strengthened(p).endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n")

def load(root):
    import llama_cpp
    import numpy as np
    if {p.name for p in root.iterdir()} != {old.FILE} or local.file_digest(root/old.FILE) != old.WEIGHT:
        raise ValueError("model digest or file set drift")
    if llama_cpp.__version__ != "0.3.23":
        raise ValueError("runtime revision drift")
    model = llama_cpp.Llama(model_path=str(root/old.FILE), n_ctx=2112, n_batch=128,
        n_ubatch=128, n_threads=4, n_threads_batch=4, n_gpu_layers=0,
        verbose=False, seed=old.SEED)
    template = hashlib.sha256(model.metadata.get("tokenizer.chat_template","").encode()).hexdigest()
    if model.metadata.get("general.architecture") != "qwen35" or template != "a4aee8afcf2e0711942cf848899be66016f8d14a889ff9ede07bca099c28f715":
        raise ValueError("model architecture/template drift")
    choices = [model.tokenize(x.encode(),add_bos=False,special=False) for x in LABELS]
    if any(len(x)!=1 for x in choices) or choices[0]==choices[1]:
        raise ValueError("class tokenization")
    ids = [x[0] for x in choices]
    if any(model.detokenize([i]).decode().strip()!=v for i,v in zip(ids,LABELS)):
        raise ValueError("class token roundtrip")
    # Actually generate one of the two label tokens; do not report a
    # hypothetical output token for a direct logit read.
    def restrict(_tokens, scores):
        if not all(np.isfinite(scores[i]) for i in ids) or scores[ids[0]] == scores[ids[1]]:
            raise ValueError("undecidable model verdict")
        masked = np.full_like(scores, -np.inf)
        masked[ids] = scores[ids]
        return masked
    processor = llama_cpp.LogitsProcessorList([restrict])
    counts = Counter()

    def encode(p):
        return model.tokenize(strengthened(p).encode(),add_bos=False,special=True)

    def judge(p, limit):
        tokens = encode(p)
        if not 0 < len(tokens) <= MAX_INPUT or limit != 1:
            raise ValueError("invalid judge allowance")
        model.reset()
        out = model.create_completion(prompt=tokens,max_tokens=1,temperature=0,top_p=1.0,
                                      seed=old.SEED,logits_processor=processor)
        usage = out["usage"]
        raw = out["choices"][0]["text"].strip().casefold()
        if usage["prompt_tokens"] != len(tokens) or usage["completion_tokens"] != 1 or raw not in LABELS:
            raise ValueError("judge output or metering drift")
        guard = exact_decision(split_payload(p)[2])
        label = guard if guard is not None else raw
        counts.update(calls=1,input=len(tokens),output=1,guarded=int(guard is not None),
                      guard_disagreements=int(guard is not None and guard!=raw))
        return label,len(tokens),1

    return judge,lambda p:len(encode(p)),counts,dict(
        model=old.MODEL,revision=old.REV,weight=old.WEIGHT,template=template,
        llama_cpp=llama_cpp.__version__,class_token_ids=ids,
        adapter_sha=local.file_digest(Path(__file__)))

def calibrate(root,output):
    self_test()
    judge,count,counts,config=load(root)
    rows=[]
    for suite,cases in SUITES:
        for i,(cat,q,ref,pred,abstain,expected) in enumerate(cases,1):
            p=local.cap.render_semantic_prompt(q,ref,pred,cat,abstain)
            planned=count(p)
            if not 0<planned<=512:
                raise ValueError("calibration input cap")
            start=perf_counter()
            label,n,o=judge(p,1)
            if n!=planned or o!=1:
                raise ValueError("calibration metering")
            row=dict(suite=suite,index=i,category=cat,expected=expected,decision=label,
                     guard=exact_decision(split_payload(p)[2]),input=n,output=o,
                     ms=round(1000*(perf_counter()-start),3))
            rows.append(row)
            print("SCALAR_CALIBRATION",json.dumps(row,sort_keys=True),flush=True)
    stats={}
    for suite,_ in SUITES:
        rs=[r for r in rows if r["suite"]==suite]
        stats[suite]=dict(n=len(rs),correct=sum(r["decision"]==r["expected"] for r in rs),
            false_accept=sum(r["decision"]=="correct" and r["expected"]=="incorrect" for r in rs),
            false_reject=sum(r["decision"]=="incorrect" and r["expected"]=="correct" for r in rs))
    passed=len(rows)==72 and all(r["decision"]==r["expected"] for r in rows)
    result=dict(schema=SCHEMA,config=config,suite_sha=suite_sha(),suites=stats,
                passed_gate=passed,usage=dict(counts),rows=rows)
    local.cap.dev.write_new(output,result)
    print("SCALAR_GATE",json.dumps({k:v for k,v in result.items() if k!="rows"},sort_keys=True),flush=True)

def score(a):
    self_test()
    if local.file_digest(a.calibration)!=a.calibration_sha:
        raise ValueError("calibration digest mismatch")
    gate=json.loads(a.calibration.read_text())
    judge,count,counts,config=load(a.model_dir)
    expected={(name,i):(r[0],r[-1]) for name,cases in SUITES for i,r in enumerate(cases,1)}
    seen={(r["suite"],r["index"]):(r["category"],r["decision"]) for r in gate["rows"]}
    if (gate["schema"]!=SCHEMA or gate["config"]!=config or gate["suite_sha"]!=suite_sha()
            or gate["passed_gate"] is not True or len(gate["rows"])!=72 or seen!=expected):
        raise ValueError("calibration did not pass; no benchmark scoring")
    cap=local.cap
    policy=dict(**config,schema=SCHEMA,calibration_sha=a.calibration_sha,
                rubric_id=cap.JUDGE_RUBRIC,rubric_sha=local.file_digest(Path(cap.__file__)),
                reader_revision=cap.REVISION,arm_scope="core4",
                max_calls=MAX_CALLS,max_input_tokens=MAX_TOTAL_INPUT,max_output_tokens=MAX_CALLS,
                max_input_per_request=MAX_INPUT,max_output_per_request=1)
    policy_sha=hashlib.sha256(json.dumps(policy,sort_keys=True).encode()).hexdigest()
    # Existing historical Reader replay; the Reader receives only its prepared
    # inputs and frozen trace. No labels or treatment-arm identity reach judge.
    predictions,pred_sha=cap.run(a.prepared,a.frozen,a.frozen_sha,a.reader_model,
                                 a.observations,capture_predictions=True)
    trace=json.loads(a.observations.read_text())
    whole_reader=Counter()
    for r in trace["rows"]:
        for arm in r["arms"].values():
            whole_reader.update(calls=arm["calls"],input=arm["input"],output=arm["output"])
    with tempfile.TemporaryDirectory() as tmp:
        report=cap.judge_development_local(
            a.prepared,a.frozen,a.frozen_sha,a.observations,local.file_digest(a.observations),
            a.data,Path(tmp)/"report.json",predictions=predictions,prediction_sha=pred_sha,
            judge_config_sha=policy_sha,judge=judge,count_tokens=count,
            max_calls=MAX_CALLS,max_input_tokens=MAX_TOTAL_INPUT,max_output_tokens=MAX_CALLS,
            max_input_per_request=MAX_INPUT,max_output_per_request=1,arm_scope="core4")
    report.update(strict_hybrid_judge=policy,judge_usage=dict(counts),
                  complete_historical_reader_replay_usage=dict(whole_reader),
                  calibration_usage=gate["usage"],calibration_scope="synthetic gate, not independent human validation",
                  score_scope="historical core4 development strict rubric; not official or SOTA")
    cap.dev.write_new(a.output,report)
    print("CORE4_STRICT",json.dumps({k:report[k] for k in ("totals","comparisons","judge_usage","complete_historical_reader_replay_usage","calibration_usage","score_scope")},sort_keys=True),flush=True)
    for row in report["cases"]:
        print("CORE4_CASE",json.dumps(row,sort_keys=True),flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("self-test","calibrate","score"))
    for name in ("model-dir","calibration","prepared","frozen","reader-model","observations","data","output"):
        p.add_argument("--"+name,type=Path)
    p.add_argument("--calibration-sha")
    p.add_argument("--frozen-sha")
    a=p.parse_args()
    if a.command=="self-test":
        self_test()
    elif a.command=="calibrate":
        calibrate(a.model_dir,a.output)
    else:
        score(a)
