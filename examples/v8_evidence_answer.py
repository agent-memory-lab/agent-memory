"""Same event and reader, different allowed evidence. Offline CPU integration, not a QA benchmark."""

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from time import perf_counter

from agent_memory import AgentMemory, MemoryScope
from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from agent_memory.retrieval.evidence import SourceEvidence
from agent_memory.retrieval.evidence_research_reader import (
    ExtractiveEvidenceReader, ResearchModelReply,
)

REVISION = "0fc9ddf78a1e988dac52e2dac162b0ede4fd74ab"
CASES = (
    ("What color is the Atlas car?", "The Atlas car is green.", 6),
    ("Where does Iris live?", "Iris lives in London.", 10),
    ("When is Birch Hall closed?", "Birch Hall is closed on Sundays.", 42),
    ("When is the revised Aster opening?", "Correction: Aster opens Friday, except holidays.", 46),
)


def offline_readers(path):
    import torch
    from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

    if (path / "revision").read_text().strip() != REVISION:
        raise ValueError("unexpected reader revision")
    torch.set_num_threads(2)
    tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True)
    model = AutoModelForSeq2SeqLM.from_pretrained(
        path, local_files_only=True, use_safetensors=True
    ).eval()

    def encode(prompt):
        return tokenizer(prompt, return_tensors="pt", truncation=False).input_ids

    def generate(ids, cap):
        with torch.inference_mode():
            return model.generate(ids, max_new_tokens=cap, do_sample=False, num_beams=1)[0, 1:]

    async def read(prompt, allowance):
        ids = encode(prompt)
        if ids.shape[1] > allowance.input_tokens:
            raise ValueError("unexpected input")
        tokens = await asyncio.to_thread(generate, ids, allowance.max_output_tokens)
        return ResearchModelReply(tokenizer.decode(tokens, skip_special_tokens=True),
                                  input_tokens=ids.shape[1], output_tokens=len(tokens))

    class JsonControl(ExtractiveEvidenceReader):
        @staticmethod
        def render(packet):
            return "Answer the question using only the quoted evidence.\n" + packet

    def bind(adapter):
        binding = ModelBinding(task="reader", endpoint="local", adapter_id="flan", adapter=adapter,
                               context_tokens=560, max_output_tokens=48, count_mode="exact")
        route = RouteRequest(task="reader", endpoint="local", authorized_ids={"flan"},
                             input_tokens=512, output_tokens=48, min_count_mode="exact")

        async def grant(selected, request, args):
            return selected is binding and request == route

        runtime = ModelRuntime(ModelRouter([binding]), authorize=grant,
                               count_input=lambda b, args: encode(b.adapter.render(args[0])).shape[1])
        return runtime.bind(route)

    def count_output(text):
        return len(tokenizer(text, truncation=False).input_ids)

    return {"json": bind(JsonControl(read, count_output=count_output)),
            "text": bind(ExtractiveEvidenceReader(read, count_output=count_output))}


async def compare(directory, readers):
    rows = []
    for i, (question, statement, repeats) in enumerate(CASES):
        scope = MemoryScope("synthetic", session_id=f"case-{i}")
        async with AgentMemory.local(directory / f"{i}.db", scope=scope) as memory:
            # The writer marks a complete clause. No answer key or model output enters selection.
            text = statement + " The archivist filed another copy of the document in the office." * repeats
            key = (await memory.observe(text)).event_id
            whole = SourceEvidence.from_quote(key, text)
            clause = SourceEvidence.from_quote(key, text, statement)
            row = {}
            for template, reader in readers.items():
                row[template] = {}
                for arm, options in (("whole", ((whole,),)), ("minimum", ((whole,), (clause,)))):
                    start = perf_counter()
                    result = await memory.answer_from_evidence(question, (options,), reader=reader)
                    row[template][arm] = dict(
                        status=result.status, calls=result.model_calls,
                        counted=result.counted_input, input=result.input_tokens,
                        output=result.output_tokens, answer=result.answer,
                        reader_answer=result.reader_answer, answer_source=result.answer_source,
                        elapsed_ms=round(1000 * (perf_counter() - start), 2),
                    )
                    if result.status == "answered":
                        assert result.citations == ((whole,) if arm == "whole" else (clause,))
            await memory.forget(memory_ids=[key], erase=True)
            erased = await memory.answer_from_evidence(question, (((clause,),),), reader=readers["text"])
            assert erased.status == "missing_premise" and not erased.model_calls
            rows.append(row)
    return rows


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        results = asyncio.run(compare(Path(root), offline_readers(Path(sys.argv[1]))))
    print(json.dumps(dict(revision=REVISION, synthetic=True, cases=results), indent=2))
