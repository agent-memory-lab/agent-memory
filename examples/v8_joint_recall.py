"""Compare two allocations of the same live SQLite candidates. No model or labels.

    PYTHONPATH=src python3.13 examples/v8_joint_recall.py
"""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_memory import (
    AgentMemory, MemoryScope, PluginContext, PluginKind, PluginLoader, PluginResourceLimits,
)
from agent_memory.retrieval.adaptive import AdaptiveRetriever, RetrievalNeeds
from agent_memory.retrieval.guard import GovernedCandidate
from agent_memory.retrieval.joint_packing import JointFocus
from agent_memory.retrieval.retriever_plugin import register_sqlite_lexical_retriever
from agent_memory.sqlite import SQLiteMemoryRepository


async def run(path: Path):
    scope = MemoryScope("local", session_id="demo")
    loader = PluginLoader(core_version="0.1.0")
    register_sqlite_lexical_retriever(loader, SQLiteMemoryRepository(path))
    written = set()

    class LocalOnly:
        async def resolve(self, request_scope, candidates):
            # This example owns one new, private DB and permits only its own events.
            return tuple(
                GovernedCandidate(scope, c) for c in candidates
                if request_scope == scope and c.item.id in written
            )

    try:
        await loader.load(
            "scoped-lexical", PluginKind.RETRIEVER,
            PluginContext(scope=scope, resource_limits=PluginResourceLimits(), request_id="demo"),
        )
        retriever = AdaptiveRetriever(loader.loaded, LocalOnly())
        focus = JointFocus((("train ticket", "rail ticket"), ("hotel",)))
        plan = RetrievalNeeds(primary="lexical", joint_focus=focus)
        ordinary = retriever.as_recall_pipeline(needs=RetrievalNeeds(primary="lexical"))
        joint = retriever.as_recall_pipeline(needs=plan)
        question = "train ticket, seat and hotel"
        async with AgentMemory.local(path, scope=scope, recall_pipeline=ordinary) as memory:
            for text in (
                "Train ticket for the front seat.",
                "Train ticket seat map.",
                "Train booked.",
                "Hotel cancelled except Sundays.",
            ):
                written.add((await memory.observe(text)).event_id)
            baseline = await memory.recall(question, limit=2)
            print("Original unmatched groups:", focus.missing_from(baseline))
            print("Rank order:", [i.text for i in baseline.relevant_memories])

        async with AgentMemory.local(path, scope=scope, recall_pipeline=joint) as memory:
            result = await memory.recall(question, limit=2)
            print("Joint focus:", [i.text for i in result.relevant_memories])
            print("Delivery:", result.retrieval_metadata["delivery_guard"]["status"])
            print("Unmatched phrase groups:", focus.missing_from(result))
            print("Coverage:", result.retrieval_metadata["coverage"])
    finally:
        await loader.close()


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(run(Path(directory) / "demo.sqlite"))
