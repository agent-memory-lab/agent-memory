"""Isolated bilingual retrieval smoke test. No generation or user data."""
import asyncio
import sys
import tempfile
from pathlib import Path

from agent_memory import AgentMemory, MemoryScope
from agent_memory.retrieval.sqlite_semantic import SQLiteSemanticIndex
from agent_memory.sqlite import SQLiteMemoryRepository
from agent_memory_local_models.e5 import MULTILINGUAL_SPEC, MultilingualE5Small
from v8_e5_recall import deployment


async def run(path, model):
    _, encoder = deployment(model, adapter=MultilingualE5Small, spec=MULTILINGUAL_SPEC)
    scope = MemoryScope("demo")
    index = SQLiteSemanticIndex(SQLiteMemoryRepository(path), scope, encoder.vector_spec(), "demo")
    documents = ("我的小狗喜欢吃三文鱼。", "The dentist visit is next Tuesday.", "Le train arrive à Lyon.")
    async with AgentMemory.local(path, scope=scope) as memory:
        await index.initialize()
        ids = [(await index.observe(memory, text, encoder, idempotency_key=str(i))).event_id
               for i, text in enumerate(documents)]
        hits = 0
        for query, target in zip(("What does my puppy eat?", "我哪天去看牙医？", "火车抵达哪个城市？"),
                                 ids, strict=True):
            result = await index.search(await encoder.embed_query(query), scope, limit=1)
            hits += result[0].item.id == target
        print(f"Cross-language top-1 {hits}/3")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(run(Path(tmp) / "memory.db", sys.argv[1]))
