"""R12-R8a: isolate Q4 -> Q8 Reader weight change on frozen real R3 packets.

Demand exact original prompt and Q4/Q8 token-ID sequence equality for all
50 cases before generation. No new retrieval, gold routing or delivery grant.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
from time import perf_counter

from . import v8_active_qa as qa
from . import v8_fixed_reader_preflight as fixed
from . import v8_fixed_reader_qa as alternate
from . import v8_active_score as original
from . import v8_reader_oracle_qa as private
from . import v8_shared_shard as shards

MODEL = "Qwen3.5-9B-Q8_0.gguf"
WEIGHT = "096a84703a334662086e4b46b6a4dd896bad10a46f67cd84a53cfe1420b24717"
SCHEMA = "v8-fixed-reader-precision/1"
require = fixed.require


def render(messages):
    """Reuse the original frozen Qwen serialization, not a new instruction."""
    require(len(messages) == 2 and messages[0]["role"] == "system"
            and messages[1]["role"] == "user")
    return (f"<|im_start|>system\n{messages[0]['content']}<|im_end|>\n"
            f"<|im_start|>user\n{messages[1]['content']}<|im_end|>\n"
            "<|im_start|>assistant\n<think>\n\n</think>\n\n")


def token_receipts(prompts, encode):
    rows = []
    for key in sorted(prompts):
        row, prompt, n = prompts[key]
        ids = encode(prompt)
        require(type(ids) is list and all(type(i) is int and i >= 0 for i in ids)
                and 0 < len(ids) == n == row["original_input"] <= alternate.INPUT
                and fixed.digest(prompt) == row["original_prompt_sha256"])
        rows.append(dict(case_id=key, prompt_sha256=fixed.digest(prompt), input=n,
                         token_ids_sha256=fixed.digest(json.dumps(ids, separators=(",", ":")))))
    return rows


def require_same(expected, actual):
    """Same token count alone is insufficient."""
    require(expected == actual)


def open_reader(path, precision, max_calls):
    import llama_cpp
    require(precision in ("q4", "q8") and max_calls in (0, 25)
            and (precision != "q4" or max_calls == 0))
    name, weight = (qa.MODEL, qa.WEIGHTS) if precision == "q4" else (MODEL, WEIGHT)
    require(path.name == name and llama_cpp.__version__ == "0.3.23"
            and qa.sha(path) == weight
            and (path.parent / "revision").read_text(encoding="utf-8").strip() == qa.REVISION)
    model = llama_cpp.Llama(model_path=str(path), n_ctx=1152, n_batch=128, n_ubatch=128,
                            n_threads=4, n_threads_batch=4, n_gpu_layers=0,
                            seed=20261225, verbose=False)
    require(model.metadata.get("general.architecture") == "qwen35"
            and fixed.digest(model.metadata.get("tokenizer.chat_template", "")) == qa.TEMPLATE)
    meter = Counter()

    def encode(prompt):
        return model.tokenize(prompt.encode(), add_bos=False, special=True)

    def predict(prompt):
        ids = encode(prompt)
        require(0 < len(ids) <= alternate.INPUT and meter["calls"] < max_calls)
        model.reset()
        started = perf_counter()
        result = model.create_completion(prompt=ids, max_tokens=qa.OUTPUT,
                                         temperature=0, top_p=1.0, seed=20261225)
        used, item = result["usage"], result["choices"][0]
        inp, out = used["prompt_tokens"], used["completion_tokens"]
        require(inp == len(ids) and type(out) is int and 0 <= out <= qa.OUTPUT)
        meter.update(calls=1, input=inp, output=out)
        finish = item["finish_reason"]
        raw, _, _ = qa._completion_receipt(item, inp, out, meter["calls"])
        return dict(raw=raw, finish=finish if finish in ("stop", "length") else "other",
                    output=out, ms=1000 * (perf_counter() - started))

    return encode, predict, meter


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("pin", "collect", "export"))
    p.add_argument("packets", type=Path)
    p.add_argument("weights", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--tokens", type=Path)
    p.add_argument("--token-digest")
    p.add_argument("--shard", type=int, choices=(0, 1))
    p.add_argument("--digest")
    p.add_argument("--data", type=Path)
    p.add_argument("--batch", type=Path)
    a = p.parse_args()
    cohort = shards.official_cohort()
    packet = alternate.sealed(a.packets, alternate.PACKET_SHA)
    pin = a.mode == "pin"
    encode, predict, meter = open_reader(a.weights / (qa.MODEL if pin else MODEL),
                                        "q4" if pin else "q8", 25 if a.mode == "collect" else 0)
    prompts = alternate.all_prompts(packet, render, lambda s: len(encode(s)))
    receipt = dict(schema="v8-q4-token-identity/1", packet_sha=alternate.PACKET_SHA,
                   cohort_sha=shards.cohort_digest(cohort), revision=qa.REVISION,
                   weight_sha=qa.WEIGHTS, template_sha=qa.TEMPLATE, generation_calls=0,
                   rows=token_receipts(prompts, encode), formal_gate=False)
    require(len(receipt["rows"]) == 50 and not any(meter.values()))
    if pin:
        require(all(v is None for v in (a.tokens, a.token_digest, a.shard,
                                        a.digest, a.data, a.batch)))
        print("PRECISION_Q4_TOKENS", private.write_private(a.output, receipt),
              len(receipt["rows"]), sum(r["input"] for r in receipt["rows"]), flush=True)
        return
    require(a.tokens is not None and a.token_digest is not None and a.shard is not None)
    require_same(alternate.sealed(a.tokens, a.token_digest), receipt)
    keys = shards.partition(cohort, a.shard)
    pins = dict(schema=SCHEMA, packet_sha=alternate.PACKET_SHA,
                q4_tokens_sha=a.token_digest, cohort_sha=receipt["cohort_sha"], shard=a.shard,
                revision=qa.REVISION, weight_sha=WEIGHT, template_sha=qa.TEMPLATE,
                input_limit=alternate.INPUT, output_limit=qa.OUTPUT, seed=20261225,
                formal_gate=False)
    print("PRECISION_Q8_TOKEN_IDENTITY", a.shard, len(receipt["rows"]),
          sum(r["input"] for r in receipt["rows"]), flush=True)
    if a.mode == "collect":
        require(a.digest is None and a.data is None and a.batch is None)
        rows = alternate.collect(prompts, keys, predict)
        alternate.verify_rows(rows, prompts, keys)
        used = alternate.usage(rows)
        require(used["calls"] == len(keys) == 25 and all(used[k] == meter[k] for k in used))
        seal = dict(pins, rows=rows, usage=used)
        print("PRECISION_Q8_PREDICTIONS", a.shard, private.write_private(a.output, seal),
              used, flush=True)
    else:
        require(a.digest is not None and a.data is not None and a.batch is not None)
        seal = alternate.sealed(a.output, a.digest)
        require(all(seal.get(k) == v for k, v in pins.items()))
        alternate.verify_rows(seal["rows"], prompts, keys)
        require(seal["usage"] == alternate.usage(seal["rows"]) and not any(meter.values()))
        data = original._sealed(a.data, original.DATASET_SHA256)
        value = alternate.judge_batch(seal, prompts, data, a.digest, cohort)
        print("PRECISION_Q8_JUDGE_BATCH", a.shard, private.write_private(a.batch, value),
              len(value["requests"]), flush=True)


if __name__ == "__main__":
    main()
