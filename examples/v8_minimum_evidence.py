"""Compare whole events and declared atomic spans on a fresh SQLite snapshot."""

import asyncio
import json
import tempfile
from hashlib import sha256
from pathlib import Path

from agent_memory import AgentMemory, MemoryScope
from agent_memory.retrieval.evidence import SourceEvidence, SourceSpan
from agent_memory.retrieval.minimum_evidence import minimum_evidence
from agent_memory.retrieval.packing import token_estimate


async def run(db):
    question = "When is Atlas open and what is excluded?"
    original = "Atlas opens on Monday."
    correction = "Correction: Atlas opens on Friday from May 1."
    exception = "Atlas is not open on public holidays."
    notes = "Administrative filing history. " * 12
    async with AgentMemory.local(db, scope=MemoryScope("demo", session_id="hours")) as memory:
        async def record(*clauses):
            text = notes.join(clauses)
            receipt = await memory.observe(text)
            revision = sha256(text.encode()).hexdigest()

            def locate(phrase):
                start = text.index(phrase)
                return SourceEvidence(receipt.event_id, revision, len(text),
                                      SourceSpan(start, start + len(phrase)))

            return locate(text), tuple(map(locate, clauses))

        first, (old, _) = await record(original, "Filed.")
        second, (new, closed) = await record(correction, exception)
        whole = (first, second)
        # Trusted host knows the linked clauses at write time. No keyword inference.
        compact = (old, new, closed)

        async def compare():
            bundle = await memory.recall("Atlas", limit=4, token_budget=2048)

            def choose(options, budget):
                return minimum_evidence(bundle, question, (options,), count_input=token_estimate,
                                        input_budget=budget, item_limit=3)

            return choose((whole,), 2048), choose((whole, compact), 200)

        baseline, selected = await compare()
        assert baseline.input_tokens > 200 and selected.status == "covered"
        assert [row["text"] for row in json.loads(selected.prompt)["evidence"]] == [
            original, correction, exception
        ]
        await memory.forget(memory_ids=[second.source_id], erase=True)
        _, erased = await compare()
        assert erased.status == "missing_premise" and erased.prompt is None
        return dict(whole_estimate=baseline.input_tokens, selected_estimate=selected.input_tokens,
                    budget=200, after_erasure=erased.status)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        print(json.dumps(asyncio.run(run(Path(root) / "demo.db"))))
