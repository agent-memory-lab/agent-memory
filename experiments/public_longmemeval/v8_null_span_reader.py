"""One-pass unanswerable-aware QA on the existing frozen spans. Research only."""
import asyncio
import json
from time import perf_counter

from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from examples.v8_span_selector import REVISION, SpanQAReader, best_context_span
from . import v8_reader_delivery as src

READERS = {"mini": REVISION, "roberta": "adc3b06f79f797d1c575d5479d6f5efe54a9e3b4"}


def bind(name, path, sent, audit):
    # Use the #71 MiniLM implementation for both tokenizers. Weight checks precede launch.
    import torch
    from transformers import AutoModelForQuestionAnswering, AutoTokenizer
    if (path / "revision").read_text().strip() != READERS[name]:
        raise ValueError("reader revision drift")
    torch.set_num_threads(2)
    tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True, use_fast=True)
    model = AutoModelForQuestionAnswering.from_pretrained(
        path, local_files_only=True, use_safetensors=True).eval()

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
        if count > min(256, allowance.input_tokens):
            raise ValueError("span QA input exceeds reservation")
        sent.append(packet)
        ordinal, answer = await asyncio.to_thread(infer, context, regions, batch)
        return ordinal, answer, count

    adapter = SpanQAReader(transport, count_output=lambda text: len(
        tokenizer(text, truncation=False, add_special_tokens=False).input_ids), audit=audit)
    binding = ModelBinding(task="reader", endpoint="local", adapter_id=name,
                           adapter=adapter, context_tokens=304, max_output_tokens=48,
                           count_mode="exact")
    route = RouteRequest(task="reader", endpoint="local", authorized_ids={name},
                         input_tokens=256, output_tokens=48, min_count_mode="exact")

    async def grant(selected, request, args):
        return selected is binding and request == route

    runtime = ModelRuntime(ModelRouter([binding]), authorize=grant,
                           count_input=lambda b, args: encode(args[0])[2].input_ids.numel())
    return runtime.bind(route), lambda packet: encode(packet)[2].input_ids.numel()


def runner(root, name):
    sent, audit = [], []
    reader, count = bind(name, root / name, sent, audit.append)

    async def read(memory, question, refs, packet):
        sent.clear()
        audit.clear()
        size = count(packet)
        if size > 256:
            return dict(status="retokenized_overflow", calls=0, planned=size)
        start = perf_counter()
        answer = await memory.answer_from_evidence(question, ((refs,),), reader=reader)
        ms = round(1000 * (perf_counter() - start), 2)
        if (sent != [packet] or len(audit) != 1 or answer.total_model_calls != 1
                or not 0 < size == answer.input_tokens == answer.counted_input <= 256
                or answer.output_tokens != 0 or answer.status not in ("proposed", "abstained")
                or answer.citations != (refs if answer.answer else ())
                or len(answer.reader_citations) != int(bool(answer.answer))
                or any(k not in refs for k in answer.reader_citations)):
            raise ValueError("invalid span delivery")
        src.validate_generation_audit(audit[0], 1, 0, answer.citations)
        keep = False
        if answer.answer:
            text = json.loads(packet)["evidence"][refs.index(answer.reader_citations[0])]["text"]
            keep = src.span_supported(question, answer.answer, text)
        return dict(status=audit[0]["reason"], calls=1, input=size, output=0,
                    extracted=audit[0]["rendered_tokens"], ms=ms, keep=keep,
                    final=src.literal_digest(answer.answer), declared=src.coordinates(answer.reader_citations))

    return read
