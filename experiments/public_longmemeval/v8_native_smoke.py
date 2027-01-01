"""One-shot SQLite transport smoke on synthetic facts only. No benchmark claims."""
import asyncio
import hashlib
import json
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from agent_memory import AgentMemory
from agent_memory.domain import MemoryQuery
from agent_memory.retrieval.evidence_research import (
    EvidenceResearchLoop,
    QueryContract,
    ResearchLimits,
)
from agent_memory.retrieval.evidence_research_adapters import SQLiteResearchBackend
from agent_memory.retrieval.evidence_research_reader import (
    BoundedJsonResearchReader,
    ResearchModelReply,
)
from agent_memory.retrieval.reviewed_qa import answer_reviewed_question

WEIGHTS = "cd76ec205963b3b33350093e6904d9de16c4e666fd104e1f632d25c7f15f2a13"
TEMPLATE = "a4aee8afcf2e0711942cf848899be66016f8d14a889ff9ede07bca099c28f715"
LIMITS = ResearchLimits(max_rounds=1, max_model_calls=2, max_elapsed_ms=300000,
                        reader_output_tokens=192)
INPUT = 1280
CASES = (
    ("The Lantern workshop is in Oslo.", "In which city is the Lantern workshop?", "oslo"),
    ("The Maple seminar is in Lima.", "In which city is the Maple seminar?", "lima"),
    ("The Cedar seminar starts at noon.", "In which city is the Cedar seminar?", None),
)


def require(ok):
    if not ok:
        raise ValueError("native_smoke_guard")


def load(path):
    import llama_cpp

    with path.open("rb") as f:
        require(hashlib.file_digest(f, "sha256").hexdigest() == WEIGHTS)
    require(llama_cpp.__version__ == "0.3.23")
    model = llama_cpp.Llama(model_path=str(path), n_ctx=1536, n_batch=128, n_ubatch=128,
                            n_threads=4, n_threads_batch=4, n_gpu_layers=0,
                            seed=20261225, verbose=False)
    require(model.metadata.get("general.architecture") == "qwen35"
            and hashlib.sha256(model.metadata["tokenizer.chat_template"].encode()).hexdigest()
            == TEMPLATE)
    return model


async def case(model, memory, fact, question, expected):
    await memory.remember(fact)
    query = MemoryQuery(memory.scope, question + " Answer with just the city name.",
                        token_budget=INPUT, include_current_state=False, request_id="native-smoke")
    cache, meter, receipts = {}, Counter(), []

    def encode(prompt):
        require("<|" not in prompt)
        system, body = prompt.split("INPUT_JSON=", 1)
        rendered = (f"<|im_start|>system\n{system}INPUT_JSON=<|im_end|>\n<|im_start|>user\n{body}"
                    "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n")
        return model.tokenize(rendered.encode(), add_bos=False, special=True)

    def count(prompt):
        return len(encode(prompt))

    def observe(*receipt):
        receipts.append(receipt)

    async def generate(stage, prompt, allowance):
        ids = encode(prompt)
        require(0 < len(ids) <= min(INPUT, allowance.input_tokens)
                and allowance.max_output_tokens == LIMITS.reader_output_tokens
                and allowance.remaining_ms > 0 and allowance.max_model_calls == 1)
        # Share the exact Reader request only within one unchanged SQLite case.
        if stage in cache:
            prior, reply = cache[stage]
            require(stage == "read" and ids == prior)
            meter["reused"] += 1
            return reply
        require(meter["calls"] < 2)
        meter["calls"] += 1
        start = monotonic()
        model.reset()
        result = await asyncio.to_thread(
            model.create_completion, prompt=ids, max_tokens=allowance.max_output_tokens,
            temperature=0, top_p=1.0, seed=20261225,
        )
        used, item = result["usage"], result["choices"][0]
        inp, out = used["prompt_tokens"], used["completion_tokens"]
        require(inp == len(ids) and 0 < out <= allowance.max_output_tokens)
        meter.update(input=inp, output=out, elapsed_ms=int((monotonic() - start) * 1000))
        reply = ResearchModelReply(item["text"], inp, out, item["finish_reason"])
        cache[stage] = (ids, reply)
        return reply

    async def read(prompt, allowance):
        return await generate("read", prompt, allowance)

    async def verify(prompt, allowance):
        return await generate("verify", prompt, allowance)

    # Same native raw-evidence retrieval and caps. Only the second arm verifies.
    reader = BoundedJsonResearchReader(read, count_prompt_tokens=count,
                                       strict_receipts=True, receipt_observer=observe)
    baseline = EvidenceResearchLoop(SQLiteResearchBackend.from_memory(memory), reader)
    direct = await baseline.answer(replace(QueryContract.for_question(query), limits=LIMITS))
    require("read" in cache and direct.reason != "deadline_exceeded")
    reviewed = await answer_reviewed_question(
        memory, query, reader_transport=read, verifier_transport=verify,
        count_prompt_tokens=count, receipt_observer=observe, limits=LIMITS,
    )
    require(meter["reused"] == 1 and reviewed.reason != "deadline_exceeded")
    meter["verified_calls"] = int("verify" in cache)
    meter["review_completed"] = int(any(
        e.stage == "premise_review" and e.outcome == "completed" for e in reviewed.events
    ))
    meter["receipts"] = len(receipts)
    require(len(receipts) == meter["calls"] + 1)
    for name, result in (("direct", direct), ("reviewed", reviewed)):
        meter[name + "_answered"] = int(result.status == "answered")
        meter[name + "_callback_failed"] = int(result.reason == "callback_failed")
        if expected is None:
            meter[name + "_unsupported_answer"] = int(result.answer is not None)
        else:
            meter[name + "_exact"] = int(result.status == "answered"
                                         and result.answer.strip().casefold().rstrip(".") == expected)
    return meter


async def smoke(model):
    totals = Counter()
    with TemporaryDirectory() as root:
        for i, args in enumerate(CASES):
            async with AgentMemory.local(Path(root) / f"{i}.sqlite") as memory:
                totals.update(await case(model, memory, *args))
    print("NATIVE_SMOKE", json.dumps(dict(totals, cases=len(CASES), formal_gate=False),
                                     sort_keys=True), flush=True)
    require(totals["review_completed"] > 0)


if __name__ == "__main__":
    asyncio.run(smoke(load(Path(sys.argv[1]))))
