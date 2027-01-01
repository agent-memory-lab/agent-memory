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
from agent_memory.retrieval.evidence_research_contracts import EvidenceUse, ReaderAssessment
from agent_memory.retrieval.evidence_research_reader import ExtractiveEvidenceReader, GenerativeEvidenceReader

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


def best_context_span(start, end, offsets, sequence_ids, regions, *, max_span=32):
    """Best legal context span against the CLS null score; no cross-source span.

    Scores are raw model logits, not calibrated probabilities. On a tied winner
    return no proposal. Only contiguous tokens wholly inside one source qualify.
    """
    if (not start or len(start) != len(end) or len(start) != len(offsets)
            or len(start) != len(sequence_ids) or not all(map(isfinite, start))
            or not all(map(isfinite, end)) or max_span < 1):
        raise ValueError("invalid span logits")
    owners = [
        next((i for i, (left, right) in enumerate(regions, 1)
              if source == 1 and left <= a < b <= right), None)
        for (a, b), source in zip(offsets, sequence_ids, strict=True)
    ]
    best = start[0] + end[0]
    winner = None
    tied = False
    for i, owner in enumerate(owners):
        if owner is None:
            continue
        for j in range(i, min(len(owners), i + max_span)):
            if owners[j] != owner:
                break
            value = start[i] + end[j]
            if value > best:
                best = value
                winner = (owner, offsets[i][0], offsets[j][1])
                tied = False
            elif winner is not None and value == best:
                tied = True
    return None if tied else winner


class SpanQAReader(GenerativeEvidenceReader):
    """Research-only discriminative proposal through the existing bound Reader.

    The transport returns a host-located span and actual input token count.
    No text is generated; the final extracted answer still has a text cap.
    The inherited proposal path retains authorization and citation rechecks.
    """

    async def __call__(self, packet, records, allowance):
        if records or allowance.max_model_calls != 1:
            raise ValueError("one evidence packet required")
        ordinal, answer, count = await self.transport(packet, allowance)
        if type(count) is not int or not 0 < count <= allowance.input_tokens:
            raise ValueError("invalid span QA input count")
        usage = dict(model_calls=1, input_tokens=count, output_tokens=0)
        reason, tokens = "explicit_abstain", 0
        support = ()
        if ordinal is not None:
            evidence = json.loads(packet)["evidence"]
            if (type(ordinal) is not int or not 1 <= ordinal <= len(evidence)
                    or not isinstance(answer, str)
                    or not ExtractiveEvidenceReader._in_source(answer, [evidence[ordinal - 1]])):
                reason = "invalid_answer"
            else:
                tokens = self.count_output(answer)
                if type(tokens) is not int or tokens < 1:
                    raise ValueError("invalid span QA answer count")
                if self.answer_fits(answer, allowance.max_output_tokens):
                    reason = "accepted"
                    support = (EvidenceUse("answer", (str(ordinal),)),)
                else:
                    reason = "rendered_count_over_budget"
        if self.audit is not None:
            self.audit(dict(reason=reason, rendered_tokens=tokens, output_cap_reached=False))
        return ReaderAssessment(answer=answer.strip() if support else "", supports=support, **usage)


def offline_span_reader(path, sent, audit):
    """One MiniLM SQuAD2 forward pass on the frozen evidence, with exact offsets."""
    import torch
    from transformers import AutoModelForQuestionAnswering, AutoTokenizer

    if ((path / "revision").read_text().strip() != REVISION
            or sha256((path / "model.safetensors").read_bytes()).hexdigest() != WEIGHTS):
        raise ValueError("unapproved span QA model")
    tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True, use_fast=True)
    model = AutoModelForQuestionAnswering.from_pretrained(
        path, local_files_only=True, use_safetensors=True
    ).eval()

    def encode(packet):
        data = json.loads(packet)
        pieces = [e["text"] for e in data["evidence"]]
        regions, pos = [], 0
        for piece in pieces:
            regions.append((pos, pos + len(piece)))
            pos += len(piece) + 2
        context = "\n\n".join(pieces)
        batch = tokenizer(data["question"], context, return_offsets_mapping=True,
                          truncation=False, return_tensors="pt")
        return context, regions, batch

    def infer(context, regions, batch):
        with torch.inference_mode():
            logits = model(**{k: v for k, v in batch.items() if k != "offset_mapping"})
        hit = best_context_span(logits.start_logits[0].tolist(), logits.end_logits[0].tolist(),
                                batch["offset_mapping"][0].tolist(), batch.sequence_ids(0), regions)
        if hit is None:
            return None, ""
        ordinal, a, b = hit
        return ordinal, context[a:b]

    async def transport(packet, allowance):
        context, regions, batch = encode(packet)
        count = batch.input_ids.numel()
        if count > min(512, allowance.input_tokens):
            raise ValueError("span QA input exceeds reservation")
        sent.append(json.loads(packet))
        ordinal, answer = await asyncio.to_thread(infer, context, regions, batch)
        return ordinal, answer, count

    adapter = SpanQAReader(transport, count_output=lambda text: len(
        tokenizer(text, truncation=False, add_special_tokens=False).input_ids), audit=audit)
    binding = ModelBinding(task="reader", endpoint="local", adapter_id="minilm-span-qa",
                           adapter=adapter, context_tokens=560, max_output_tokens=48,
                           count_mode="exact")
    route = RouteRequest(task="reader", endpoint="local", authorized_ids={"minilm-span-qa"},
                         input_tokens=512, output_tokens=48, min_count_mode="exact")

    async def grant(selected, request, args):
        return selected is binding and request == route

    runtime = ModelRuntime(ModelRouter([binding]), authorize=grant,
                           count_input=lambda b, args: encode(args[0])[2].input_ids.numel())
    return runtime.bind(route)
