"""R12-R5c: one independent Reader on the exact historical R3 packet.

All 50 blind packet identities and native template counts are checked before
any generation. No retrieval changes, no gold before the frozen prediction.
Oversize native templates are reported, not truncated.
"""
import argparse
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

from . import v8_active_qa as qa
from . import v8_active_score as original
from . import v8_fixed_reader_preflight as fixed
from . import v8_reader_diagnostic as reader
from . import v8_reader_oracle_qa as private
from . import v8_shared_shard as shards
from . import v8_source_support_batch as batch
from . import v8_source_support_probe as support

MODEL = "Qwen_Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
REVISION = "5ba9dff45461e5bab86959be7d585609fe9e6bc3"
WEIGHT = "2fde00ce69dd4899c70d020845e2638353015bba0fdf161b3eb965f2bca4464e"
PACKET_SHA = "57418e2feef3cd59f2ed6a91d754136a18902ff6a5d9ab1d014204e7a0964729"
INPUT, OUTPUT, SEED = 512, 64, 20261225
ARM = "alternate"
require = fixed.require


@dataclass(frozen=True, slots=True)
class ReaderSpec:
    model: str
    revision: str
    weight: str
    schema: str
    direct: bool = False


DEFAULT_SPEC = ReaderSpec(MODEL, REVISION, WEIGHT, "v8-fixed-reader-qa/1")
QWEN14B_SPEC = ReaderSpec("Qwen3-14B-Q4_K_M.gguf",
    "c75e7b2d0234068f674a1bacf548ea32e27ccd29",
    "500a8806e85ee9c83f3ae08420295592451379b4f8cf2d0f41c15dffeb6b81f0",
    "v8-fixed-reader-14b-qa/1", True)


def reader_pins(spec):
    require(spec in (DEFAULT_SPEC, QWEN14B_SPEC))
    return dict(schema=spec.schema, revision=spec.revision, weight_sha=spec.weight)


def sealed(path, digest):
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == digest)
    return json.loads(raw)


def messages(row, expected):
    require(set(row) == {"case_id", "question", "date", "evidence",
                        "original_prompt_sha256", "original_input"})
    require(row["case_id"] == expected["case_id"])
    q = dict(case_id=row["case_id"], question=row["question"], question_date=row["date"])
    ev = row["evidence"]
    require(1 <= len(ev) <= 24 and len({r["source_id"] for r in ev}) == len(ev)
            and all(set(r) == {"source_id", "date", "text"} for r in ev))
    old = qa.prompt(qa.ANSWER, q, [SimpleNamespace(occurred_at=r["date"], text=r["text"]) for r in ev])
    require(fixed.digest(old) == row["original_prompt_sha256"] == expected["prompt_sha256"]
            and row["original_input"] == expected["input"])
    body = json.dumps(dict(question=q["question"], date=q["question_date"],
                           evidence=[[i, r["date"], r["text"]] for i, r in enumerate(ev, 1)]),
                      ensure_ascii=False, separators=(",", ":"))
    require(not qa.CONTROL.search(body))
    return [{"role": "system", "content": qa.ANSWER}, {"role": "user", "content": body}]


def native_prompt(msg, render):
    prompt = render(msg)
    require(type(prompt) is str and all(prompt.count(m["content"]) == 1 for m in msg))
    require(prompt.index(msg[0]["content"]) < prompt.index(msg[1]["content"]))
    return prompt


def open_reader(path, max_calls, *, spec=DEFAULT_SPEC):
    import llama_cpp
    from jinja2 import StrictUndefined
    from jinja2.sandbox import ImmutableSandboxedEnvironment
    reader_pins(spec)
    require(llama_cpp.__version__ == "0.3.23" and path.name == spec.model
            and qa.sha(path) == spec.weight
            and (path.parent / "revision").read_text().strip() == spec.revision
            and max_calls in ((0, 8, 25) if spec.direct else (0, 25)))
    model = llama_cpp.Llama(model_path=str(path), n_ctx=1152, n_batch=128, n_ubatch=128,
                            n_threads=4, n_threads_batch=4, n_gpu_layers=0,
                            seed=SEED, verbose=False)
    template = model.metadata.get("tokenizer.chat_template")
    require(model.metadata.get("general.architecture") == "qwen3"
            and type(template) is str and bool(template))
    env = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True, undefined=StrictUndefined)
    def raise_exception(value):
        raise ValueError("native template rejected messages")
    env.globals["raise_exception"] = raise_exception
    compiled = env.from_string(template)
    def special(token):
        return model.detokenize([token], special=True).decode() if token >= 0 else ""
    def render(msg):
        kwargs = dict(messages=msg, add_generation_prompt=True, tools=None,
                      bos_token=special(model.token_bos()), eos_token=special(model.token_eos()))
        if spec.direct:
            kwargs["enable_thinking"] = False
        prompt = compiled.render(**kwargs)
        if spec.direct:
            require(prompt.endswith("<think>\n\n</think>\n\n"))
        return prompt
    def encode(prompt):
        return model.tokenize(prompt.encode(), add_bos=False, special=True)
    meter = Counter()
    def predict(prompt):
        ids = encode(prompt)
        require(0 < len(ids) <= INPUT and meter["calls"] < max_calls)
        model.reset()
        t = perf_counter()
        result = model.create_completion(prompt=ids, max_tokens=OUTPUT, temperature=0,
                                         top_p=1.0, seed=SEED)
        item, used = result["choices"][0], result["usage"]
        inp, out = used["prompt_tokens"], used["completion_tokens"]
        require(inp == len(ids) and 0 <= out <= OUTPUT)
        meter.update(calls=1, input=inp, output=out)
        finish = item["finish_reason"]
        raw = item["text"] if finish == "stop" else "INVALID"
        return dict(raw=raw, finish=finish if finish in ("stop", "length") else "other",
                    output=out, ms=1000*(perf_counter()-t))
    return render, lambda s: len(encode(s)), predict, meter, fixed.digest(template)


def all_prompts(packet, render, count):
    cohort = shards.official_cohort()
    expected = fixed.read_receipts(cohort)
    require(packet["schema"] == "v8-fixed-reader-packets/1"
            and packet["receipt_sha256"] == fixed.RECEIPT_SHA256
            and packet["cohort_sha"] == shards.cohort_digest(cohort)
            and packet["generation_calls"] == 0 and packet["formal_gate"] is False
            and [r["case_id"] for r in packet["rows"]] == sorted(cohort))
    out = {}
    for row in packet["rows"]:
        key = row["case_id"]
        prompt = native_prompt(messages(row, expected[key]), render)
        n = count(prompt)
        require(type(n) is int and n > 0)
        out[key] = (row, prompt, n)
    return out


def collect(prompts, keys, predict):
    rows = []
    for key in keys:
        row, prompt, n = prompts[key]
        receipt = predict(prompt) if n <= INPUT else dict(raw=None, finish="not_run", output=0, ms=0)
        rows.append(dict(case_id=key, original_prompt_sha256=row["original_prompt_sha256"],
                         prompt_sha256=fixed.digest(prompt), input=n,
                         response_sha256=fixed.digest(receipt["raw"]) if receipt["raw"] is not None else None,
                         **receipt))
    return rows


def usage(rows):
    sent = [r for r in rows if r["finish"] != "not_run"]
    return dict(calls=len(sent), input=sum(r["input"] for r in sent),
                output=sum(r["output"] for r in sent))


def verify_rows(rows, prompts, keys):
    require([r["case_id"] for r in rows] == list(keys))
    for r in rows:
        row, prompt, n = prompts[r["case_id"]]
        require(r["original_prompt_sha256"] == row["original_prompt_sha256"]
                and r["prompt_sha256"] == fixed.digest(prompt) and r["input"] == n
                and r["finish"] in ("stop", "length", "other", "not_run")
                and type(r["output"]) is int and 0 <= r["output"] <= OUTPUT
                and type(r["ms"]) in (int, float) and 0 <= r["ms"] < float("inf"))
        if n > INPUT:
            require(r["finish"] == "not_run" and r["raw"] is None
                    and r["response_sha256"] is None and r["output"] == 0 and r["ms"] == 0)
        else:
            require(r["finish"] != "not_run" and type(r["raw"]) is str
                    and r["response_sha256"] == fixed.digest(r["raw"])
                    and (r["finish"] == "stop" or r["raw"] == "INVALID"))


def judge_batch(prediction, prompts, data, digest, cohort):
    truth = {}
    for g in data:
        key = "case-" + original.stable(g["question_id"])[:24]
        if key in cohort:
            require(key not in truth)
            truth[key] = g
    require(set(truth) == cohort and sum("_abs" in g["question_id"] for g in truth.values()) == 6)
    requests, rows = {}, []
    for r in prediction["rows"]:
        key = r["case_id"]
        packet, _, _ = prompts[key]
        g = truth[key]
        refusal = "_abs" in g["question_id"]
        ids, lost = (set(), 0) if refusal else original.labelled_turn_ids(g)
        require(not lost and (refusal or bool(ids)) and packet["question"] == g["question"]
                and packet["date"] == original.timestamp(g["question_date"]))
        sources = packet["evidence"]
        keys = [s["source_id"] for s in sources]
        require(set(keys) <= original._visible(g))
        prop = reader.proposal(r["raw"], keys) if r["raw"] is not None else dict(status="absent", cited=[])
        refs = dict(full=None, cited=None, correctness=None)
        def add(axis, payload):
            req = dict(case_id=key, axis=axis, payload=payload)
            k = batch.request_id(**req)
            require(k not in requests or requests[k] == req)
            requests[k] = req
            return k
        if prop["status"] == "hypothesis":
            q = support.canonical(dict(question=packet["question"], as_of=packet["date"]))
            for view in ("full", "cited"):
                evidence = tuple(support.canonical(dict(ordinal=i, date=s["date"], text=s["text"]))
                                 for i, s in enumerate(sources, 1)
                                 if view == "full" or s["source_id"] in prop["cited"])
                refs[view] = add(support.AXIS, dict(question=q, evidence=evidence, answer=prop["private_answer"]))
        if prop["status"] in ("hypothesis", "abstain"):
            value = prop["private_answer"] if prop["status"] == "hypothesis" else "ABSTAIN"
            refs["correctness"] = add("official", (g["question_type"], packet["question"], g["answer"],
                                                   value, refusal, None))
        a = dict(proposal_status=prop["status"], packed_hits=len(ids.intersection(keys)),
                 cited_hits=len(ids.intersection(prop["cited"])), reader_usage={k:r[k] for k in ("input","output","ms")},
                 original_prompt_sha256=r["original_prompt_sha256"], prompt_sha256=r["prompt_sha256"],
                 response_sha256=r["response_sha256"], finish=r["finish"], input_fit=r["input"] <= INPUT,
                 requests=refs)
        rows.append(dict(case_id=key, category=g["question_type"], abstain=refusal,
                         required=len(ids), arms={ARM:a}))
    out = dict(schema="v8-support-judge-batch/1", shard=prediction["shard"],
               cohort_sha=prediction["cohort_sha"], prediction_sha=digest,
               reader_usage=prediction["usage"], rows=rows, requests=requests)
    batch.validate(out, arms=(ARM,))
    require(len(requests) <= 75)
    return out


def main(spec=DEFAULT_SPEC):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("collect", "export"))
    parser.add_argument("packets", type=Path)
    parser.add_argument("weights", type=Path)
    parser.add_argument("prediction", type=Path)
    parser.add_argument("--shard", type=int, required=True, choices=(0, 1))
    parser.add_argument("--digest")
    parser.add_argument("--data", type=Path)
    parser.add_argument("--batch", type=Path)
    args = parser.parse_args()
    cohort = shards.official_cohort()
    keys = shards.partition(cohort, args.shard)
    packet = sealed(args.packets, PACKET_SHA)
    render, count, predict, meter, template = open_reader(args.weights / spec.model,
        25 if args.mode == "collect" else 0, spec=spec)
    prompts = all_prompts(packet, render, count)
    pins = dict(reader_pins(spec), packet_sha=PACKET_SHA,
                cohort_sha=shards.cohort_digest(cohort), shard=args.shard,
                template_sha=template, input_limit=INPUT,
                output_limit=OUTPUT, seed=SEED, formal_gate=False)
    if args.mode == "collect":
        require(args.digest is None and args.data is None and args.batch is None)
        print("FIXED_READER_NATIVE_PREFLIGHT", template, len(prompts),
              sum(n <= INPUT for _,_,n in prompts.values()), flush=True)
        rows = collect(prompts, keys, predict)
        verify_rows(rows, prompts, keys)
        used = usage(rows)
        require(all(used[k] == meter[k] for k in used))
        seal = dict(pins, rows=rows, usage=used)
        print("FIXED_READER_PREDICTIONS", args.shard, private.write_private(args.prediction, seal), used, flush=True)
    else:
        require(args.digest is not None and args.data is not None and args.batch is not None)
        seal = sealed(args.prediction, args.digest)
        require(all(seal.get(k) == v for k,v in pins.items()))
        verify_rows(seal["rows"], prompts, keys)
        require(seal["usage"] == usage(seal["rows"]) and not any(meter.values()))
        data = original._sealed(args.data, original.DATASET_SHA256)
        value = judge_batch(seal, prompts, data, args.digest, cohort)
        print("FIXED_READER_JUDGE_BATCH", args.shard, private.write_private(args.batch, value),
              len(value["requests"]), flush=True)


if __name__ == "__main__":
    main()
