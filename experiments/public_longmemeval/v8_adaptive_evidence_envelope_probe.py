"""Adaptive facade regression for explicit evidence envelope on PR #71 + #72.

The pinned FLAN tokenizer counts the canonical JSON input; no model dispatch,
benchmark labels or real corpus. Ordinary recall, host caps and erasure remain guarded.
"""
import asyncio
import json
import os
import tempfile
from pathlib import Path

from tokenizers import Tokenizer
from agent_memory import AgentMemory, MemoryScope, PluginContext, PluginKind, PluginLoader, PluginResourceLimits
from agent_memory.candidate_guard import GovernedCandidate
from agent_memory.model_execution import ModelRuntime
from agent_memory.model_routing import ModelBinding, ModelRouter, RouteRequest
from agent_memory.retrieval.bundle import BundleBudget
from agent_memory.retrieval.evidence import SourceEvidence
from agent_memory.retrieval.adaptive import AdaptiveRetriever, RetrievalNeeds
from agent_memory.retrieval.retriever_plugin import register_sqlite_lexical_retriever
from agent_memory.runtime import MemoryLimits
from agent_memory.sqlite import SQLiteMemoryRepository

SCOPE = MemoryScope("audit", session_id="handoff")
QUESTION = "When does Atlas open?"
PHRASE = "Atlas opens Friday, except holidays."
TEXT = PHRASE + " Administrative filing history." * 36
TOKENIZER = Tokenizer.from_file(str(Path(os.environ["RUNNER_TEMP"]) / "tokenizer.json"))


class Resolver:
    def __init__(self):
        self.waves = []

    async def resolve(self, scope, candidates):
        self.waves.append(tuple((c.item.id, c.item.text, c.item.metadata.get("source_revision"))
                                for c in candidates))
        return tuple(GovernedCandidate(scope, c) for c in candidates)


async def forbidden(*args):
    raise AssertionError("source-only preparation must not dispatch or authorize a model")


def bind():
    binding = ModelBinding(task="reader", endpoint="local", adapter_id="audit", adapter=forbidden,
                           context_tokens=4096, max_output_tokens=64, count_mode="exact")
    route = RouteRequest(task="reader", endpoint="local", authorized_ids={"audit"},
                         input_tokens=256, output_tokens=32, min_count_mode="exact")
    runtime = ModelRuntime(ModelRouter([binding]), authorize=forbidden,
                           count_input=lambda binding, args: len(TOKENIZER.encode(args[0], add_special_tokens=True).ids))
    return runtime, runtime.bind(route)


async def run(db):
    async with AgentMemory.local(db, scope=SCOPE) as memory:
        key = (await memory.remember(TEXT)).event_id
    ref = SourceEvidence.from_quote(key, TEXT, PHRASE)
    premises = (((ref,),),)
    loader = PluginLoader(core_version="0.1.0")
    register_sqlite_lexical_retriever(loader, SQLiteMemoryRepository(db))
    try:
        await loader.load("scoped-lexical", PluginKind.RETRIEVER,
                          PluginContext(scope=SCOPE, resource_limits=PluginResourceLimits(max_candidates=32),
                                        request_id="handoff-option"))
        resolver = Resolver()
        rt, reader = bind()
        results = {}
        adaptive = AdaptiveRetriever(loader.loaded, resolver, max_candidates=32)
        needs = RetrievalNeeds(primary="lexical", candidate_token_budget=1024)
        # Compare fixed and host-selected needs. Invalid envelope values fail at binding.
        for bad in (True, 1200, {"max_tokens": 1200}):
            try:
                adaptive.as_recall_pipeline(needs=needs, evidence_bundle_budget=bad)
            except TypeError:
                pass
            else:
                raise AssertionError("invalid envelope accepted")
        for name, envelope, host_cap in (
            ("default", None, 1200),
            ("explicit", BundleBudget(max_tokens=1200), 1200),
            ("selector", BundleBudget(max_tokens=1200), 1200),
            ("host_cap", BundleBudget(max_tokens=1200), 64),
        ):
            seen = []
            def select(query):
                seen.append(query)
                return needs
            kwargs = {"select_needs": select} if name == "selector" else {"needs": needs}
            pipeline = adaptive.as_recall_pipeline(
                **kwargs, bundle_budget=BundleBudget(max_tokens=64),
                evidence_bundle_budget=envelope)
            async with AgentMemory.local(db, scope=SCOPE, recall_pipeline=pipeline,
                                         limits=MemoryLimits(max_context_tokens=host_cap)) as memory:
                before = await memory.recall(QUESTION)
                first_wave = resolver.waves[-1]
                packet = await memory.prepare_evidence(QUESTION, premises, reader=reader, input_budget=256)
                second_wave = resolver.waves[-1]
                ordinary = await memory.recall(QUESTION)
                assert first_wave == second_wave == resolver.waves[-1]
                assert first_wave and any(row[0] == key for row in first_wave)
                assert not before.relevant_memories and not ordinary.relevant_memories
                assert before.retrieval_metadata["adaptive_candidate_capacity"] == 32
                assert before.retrieval_metadata["candidate_token_budget"] == 1024
                assert before.retrieval_metadata["delivery_guard"]["status"] == "validated"
                assert not rt.receipts
                if name in ("explicit", "selector"):
                    assert packet.status == "covered" and packet.citations == (ref,)
                    assert 0 < packet.input_tokens <= 256
                    assert json.loads(packet.prompt)["evidence"][0]["text"] == PHRASE
                    tight = await memory.prepare_evidence(QUESTION, premises, reader=reader,
                                                          input_budget=packet.input_tokens-1)
                    assert tight.status == "over_budget" and not tight.citations and not tight.prompt
                    results["tight_reader"] = tight.status
                else:
                    assert packet.status == "missing_premise" and not packet.citations
                results[name] = dict(status=packet.status, input_tokens=packet.input_tokens,
                                     candidate_count=len(first_wave), ordinary_count=len(ordinary.relevant_memories),
                                     citations=len(packet.citations))
                if name == "selector":
                    assert len(seen) == 4 and all(q.scope == SCOPE for q in seen)
                    assert all(q.token_budget <= host_cap for q in seen)
        pipeline = adaptive.as_recall_pipeline(needs=needs,
                                              bundle_budget=BundleBudget(max_tokens=64),
                                              evidence_bundle_budget=BundleBudget(max_tokens=1200))
        async with AgentMemory.local(db, scope=SCOPE, recall_pipeline=pipeline) as memory:
            await memory.forget(memory_ids=[key], erase=True)
            erased = await memory.prepare_evidence(QUESTION, premises, reader=reader)
            assert not erased.prompt and not erased.citations
            results["after_erasure"] = erased.status
        assert not rt.receipts
        return dict(budget=256, model_calls=0, results=results)
    finally:
        await loader.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        print(json.dumps(asyncio.run(run(Path(root) / "memory.db")), sort_keys=True))
