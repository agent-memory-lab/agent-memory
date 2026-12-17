"""Same event and reader, different allowed evidence. Offline CPU integration, not a QA benchmark."""

import asyncio
from collections import Counter
import json
import sys
import tempfile
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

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


def offline_readers(path, sent):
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

    class ObservedReader(ExtractiveEvidenceReader):
        async def __call__(self, packet, records, allowance):
            sent.append(json.loads(packet))
            return await super().__call__(packet, records, allowance)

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
            "text": bind(ObservedReader(read, count_output=count_output))}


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
                for arm, options in (("whole", (((whole,),),)),
                                     ("minimum", (((whole,), (clause,)),)), ("discovered", None)):
                    start = perf_counter()
                    result = await memory.answer_from_evidence(
                        question, options, reader=reader, discover=options is None,
                    )
                    row[template][arm] = dict(
                        status=result.status, calls=result.model_calls,
                        counted=result.counted_input, input=result.input_tokens,
                        output=result.output_tokens, answer=result.answer,
                        reader_answer=result.reader_answer, answer_source=result.answer_source,
                        elapsed_ms=round(1000 * (perf_counter() - start), 2),
                    )
                    if result.status in ("answered", "proposed"):
                        assert result.citations == ((whole,) if arm == "whole" else (clause,))
            await memory.forget(memory_ids=[key], erase=True)
            erased = await memory.answer_from_evidence(question, (((clause,),),), reader=readers["text"])
            assert erased.status == "missing_premise" and not erased.model_calls
            rows.append(row)
    return rows


async def mixed(directory, reader, sent):
    """Observe actual native candidates and Reader inputs without providing labels."""
    from v8_e5_recall import DOCUMENTS, QUESTIONS, SCOPE

    frozen = []
    async with AgentMemory.local(directory / "shared.db", scope=SCOPE) as memory:
        ids = {(await memory.observe(text)).event_id: i for i, text in enumerate(DOCUMENTS)}
        retrieve = memory.provider.retrieve_event_candidates

        async def record(query):
            bundle = await retrieve(query)
            pool.update(ids[m.id] for m in bundle.relevant_memories)
            return bundle

        with patch.object(memory.provider, "retrieve_event_candidates", record):
            for question in QUESTIONS:
                pool = set()
                sent.clear()
                result = await memory.answer_from_evidence(question, reader=reader, discover=True)
                assert result.premise_source == "discovered"
                assert result.model_calls == len(sent)
                selected = {ids[e["id"]] for packet in sent for e in packet["evidence"]}
                delivered = {ids[s.source_id] for s in result.citations}
                assert delivered <= selected <= pool
                if result.model_calls:
                    assert 0 < result.input_tokens == result.counted_input <= 512
                    assert 0 <= result.output_tokens <= 48
                frozen.append((pool, selected, delivered, result))

    # Join scorer-side labels only after all answers and source sets are frozen.
    from v8_e5_recall import REQUIRED
    from v8_reader_probe import ANCHORS, classify

    rows = []
    for (pool, selected, delivered, result), needs, groups in zip(frozen, REQUIRED, ANCHORS, strict=True):
        needed = set(needs)
        source = {"pool": pool, "delivered": delivered}
        outcome = classify(result.answer or "", groups, needed, source)
        if needed <= selected and not needed <= delivered:
            outcome = result.status
        rows.append(dict(
            pool=sorted(pool), selected=sorted(selected), delivered=sorted(delivered),
            pool_complete=needed <= pool, selected_complete=needed <= selected,
            delivered_complete=needed <= delivered, status=result.status,
            reader_answer=result.reader_answer, answer=result.answer, answer_source=result.answer_source,
            calls=result.model_calls, input=result.input_tokens or 0, output=result.output_tokens or 0,
            outcome=outcome,
        ))
    totals = {k: sum(row[k] for row in rows) for k in (
        "pool_complete", "selected_complete", "delivered_complete", "calls", "input", "output",
    )}
    return dict(questions=len(rows), **totals, outcomes=dict(Counter(r["outcome"] for r in rows)),
                answer_accuracy=None, per_question=rows)


async def main(directory, path):
    sent = []
    readers = offline_readers(path, sent)
    cases = await compare(directory, readers)
    diagnostic = await mixed(directory, readers["text"], sent)
    return dict(revision=REVISION, synthetic=True, cases=cases, mixed=diagnostic)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        results = asyncio.run(main(Path(root), Path(sys.argv[1])))
    print(json.dumps(results, indent=2))
