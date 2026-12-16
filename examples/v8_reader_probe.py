"""Offline, English development diagnostic. Literal answer anchors are not a QA judge."""
import asyncio
import re
from pathlib import Path

from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from agent_memory.retrieval.evidence_research_contracts import CallAllowance, ReaderAssessment

# Each group is required, slash separates acceptable surface variants.
ANCHORS = (
    ("green/emerald",), ("tuesday",), ("salmon", "rice"), ("sweater",),
    ("may",), ("chair/chairs", "red"), ("weekdays/weekday",), ("seven/7",),
    ("free", "reservation/reservations"), ("no/excluded",), ("monday", "friday"),
    ("no/not",), ("noon", "courtyard"), ("kitten/cat", "dusk"),
    ("sunday", "saturday"), ("brighton", "express"),
)


def classify(answer, groups, needed, row):
    words = set(re.findall(r"[a-z0-9]+", answer.lower()))
    if not needed <= row["pool"]:
        return "missing_candidate"
    if not needed <= row["delivered"]:
        return "missing_delivery"
    if not all(words.intersection(group.split("/")) for group in groups):
        return "reader_anchor_miss"
    return "supported_anchor_hit"


async def evaluate(path, questions, required, arms):
    import torch
    from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

    torch.set_num_threads(2)
    tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True)
    model = AutoModelForSeq2SeqLM.from_pretrained(
        path, use_safetensors=True, local_files_only=True
    ).eval()

    def encode(question, texts):
        prompt = "Answer from the notes.\n" + "\n".join(texts) + "\nQuestion: " + question
        return tokenizer(prompt, return_tensors="pt", truncation=False).input_ids

    def generate(ids, cap):
        with torch.inference_mode():
            return model.generate(ids, max_new_tokens=cap, do_sample=False, num_beams=1)[0, 1:]

    async def read(question, texts, allowance):
        ids = encode(question, texts)
        tokens = await asyncio.to_thread(generate, ids, allowance.max_output_tokens)
        return ReaderAssessment(answer=tokenizer.decode(tokens, skip_special_tokens=True),
                                model_calls=1, input_tokens=ids.shape[1], output_tokens=len(tokens))

    binding = ModelBinding(task="reader", endpoint="local", adapter_id="flan", adapter=read,
                           context_tokens=560, max_output_tokens=48, count_mode="exact")
    request = RouteRequest(task="reader", endpoint="local", authorized_ids={"flan"},
                           input_tokens=512, output_tokens=48, min_count_mode="exact")

    async def authorize(selected, route, args):
        return selected is binding and route == request

    runtime = ModelRuntime(ModelRouter([binding]), authorize=authorize,
                           count_input=lambda b, a: encode(*a[:2]).shape[1])
    reader = runtime.bind(request)
    results = {}
    for mode, rows in arms.items():
        counts = dict(missing_candidate=0, missing_delivery=0, reader_anchor_miss=0,
                      supported_anchor_hit=0, input_overflow=0)
        inputs = outputs = 0
        for i, (q, row) in enumerate(zip(questions, rows, strict=True)):
            if encode(q, row["texts"]).shape[1] > 512:
                counts["input_overflow"] += 1
                continue
            assessment = await reader(q, row["texts"], CallAllowance(f"{mode}-{i}",512,48,1,60000))
            inputs += assessment.input_tokens
            outputs += assessment.output_tokens
            needed = {f"m{v:02}" for v in required[i]}
            counts[classify(assessment.answer, ANCHORS[i], needed, row)] += 1
        results[mode] = dict(counts, input_tokens=inputs, output_tokens=outputs)
    return {"revision": (Path(path) / "revision").read_text().strip(), "arms": results}
