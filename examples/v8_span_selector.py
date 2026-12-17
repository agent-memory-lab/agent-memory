"""Optional CPU diagnostic using deepset/minilm-uncased-squad2 (CC BY 4.0).

Source and model card: https://huggingface.co/deepset/minilm-uncased-squad2
An answerable span nominates an event. The model never supplies the final answer.
"""
import asyncio
import json
from math import isfinite
from hashlib import sha256

from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from agent_memory.retrieval.evidence_research_contracts import ReaderAssessment

REVISION = "8a0111575f579698cae155af069d4b4db6fbe6a7"
WEIGHTS = "240478c7251d5e55be35feb47177054b960259b9328af662ea3cee87ce9755a6"


def choose(scores):
    """Abstain on no positive span or multiple plausible sources."""
    if not all(map(isfinite, scores)):
        return ""
    positive = [str(i) for i, score in enumerate(scores, 1) if score > 0]
    return positive[0] if len(positive) == 1 else ""


def offline_selector(path):
    import torch
    from transformers import AutoModelForQuestionAnswering, AutoTokenizer

    if ((path / "revision").read_text().strip() != REVISION
            or sha256((path / "model.safetensors").read_bytes()).hexdigest() != WEIGHTS):
        raise ValueError("unapproved span selector")
    tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True, use_fast=True)
    model = AutoModelForQuestionAnswering.from_pretrained(
        path, local_files_only=True, use_safetensors=True
    ).eval()

    def encode(prompt):
        packet = json.loads(prompt)
        docs = [e["text"] for e in packet["evidence"]]
        if not 1 <= len(docs) <= 4:
            raise ValueError("selector accepts one to four sources")
        batch = tokenizer([packet["question"]] * len(docs), docs, padding=True,
                          truncation=False, return_tensors="pt")
        if batch.input_ids.shape[1] > 512:
            raise ValueError("pair exceeds model context")
        return batch

    def infer(batch):
        with torch.inference_mode():
            logits = model(**batch)
            scores = []
            for i, (start, end) in enumerate(zip(logits.start_logits, logits.end_logits, strict=True)):
                doc = [j for j, source in enumerate(batch.sequence_ids(i)) if source == 1]
                # Compare a contiguous context span to the SQuAD2 null span at CLS.
                best = (start[doc].cummax(0).values + end[doc]).max()
                scores.append((best - start[0] - end[0]).item())
            return choose(scores)

    async def select(prompt, records, allowance):
        batch = encode(prompt)
        count = batch.input_ids.numel()
        if records or count > allowance.input_tokens:
            raise ValueError("out-of-budget selector")
        decision = await asyncio.to_thread(infer, batch)
        return ReaderAssessment(answer=decision, model_calls=1, input_tokens=count, output_tokens=0)

    binding = ModelBinding(task="reader", endpoint="local", adapter_id="minilm-span", adapter=select,
                           context_tokens=513, max_output_tokens=1, count_mode="exact")
    route = RouteRequest(task="reader", endpoint="local", authorized_ids={"minilm-span"},
                         input_tokens=512, output_tokens=1, min_count_mode="exact")

    async def grant(selected, request, args):
        return selected is binding and request == route

    runtime = ModelRuntime(ModelRouter([binding]), authorize=grant,
                           count_input=lambda b, args: encode(args[0]).input_ids.numel())
    return runtime.bind(route)
