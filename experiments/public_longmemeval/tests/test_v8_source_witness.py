from types import SimpleNamespace
import pytest
from experiments.public_longmemeval import v8_source_witness as w

def item(text):
    return SimpleNamespace(id="a",text=text)

def test_source_prefix_is_verbatim_and_bound():
    text="user: My favorite winter activity is downhill skiing. I enjoy talking to friends."
    ref=w.prefix(item(text),w.terms("skiing"))
    assert ref is not None
    assert text[ref.span.start:ref.span.end]=="user: My favorite winter activity is downhill skiing."
    assert ref.source_chars==len(text)
    assert w.covers((ref,),(ref,))

@pytest.mark.parametrize("text",[
    "user: My favorite winter activity is downhill skiing. Actually I prefer swimming.",
    "user: My favorite winter activity is downhill skiing. I changed my mind.",
    "user: My favorite winter activity is downhill skiing. I started on Monday.",
    "user: It is a very popular form of skiing. I enjoy it.",
    "user: My favorite activity might be downhill skiing. I enjoy it.",
    "user: Is your favorite winter activity downhill skiing? I enjoy it.",
    "user: My favorite winter activity is downhill skiing.",
    "user: My favorite winter activity is downhill skiing. I go 5 times a year.",
])
def test_unsafe_or_unhelpful_prefix_not_proposed(text):
    assert w.prefix(item(text),w.terms("skiing")) is None

def test_missing_anchor_not_proposed():
    assert w.prefix(item("user: My favorite winter activity is downhill skiing. I enjoy it."),w.terms("swimming")) is None

def test_original_system_not_shortened():
    assert w.control.digest(w.multi.SYSTEM)==w.SYSTEM_SHA

def test_guarded_planning_keeps_baseline_and_rejects_erased_source(tmp_path):
    import asyncio
    from dataclasses import replace
    async def run():
        q="What is my favorite winter activity and my preferred breakfast?"
        rows=[
            w.src.BlindSession("a","2025-01-01T00:00:00+00:00",
                               "user: My favorite winter activity is downhill skiing."),
            w.src.BlindSession("b","2025-01-02T00:00:00+00:00",
                               "user: My preferred breakfast is fresh scrambled eggs. "+"I enjoy discussing the menu with friends. "*40),
        ]
        scope=w.src.MemoryScope("development",session_id="witness-test")
        db=tmp_path/"w.db"
        pipe=w.plan.EnvelopePool(await w.src.seed(db,scope,q,rows))
        pipe.arm="envelope"
        def count(s):
            return len(s.split())
        runtime,reader=w.native.bind(count)
        async with w.src.AgentMemory.local(db,scope=scope,recall_pipeline=pipe,
                                           limits=w.src.CANDIDATE_LIMITS) as memory:
            query,bundle,_=await memory._evidence_candidates(q)
            snap=w.plan.snapshot_delivery_bundle(bundle)
            counter=reader.evidence_counter(query,w.CAP)
            ref=w.SourceEvidence.from_quote("a",rows[0].text)
            baseline=await memory.prepare_evidence(q,(( (ref,), ),),reader=reader,input_budget=w.CAP)
            diag={"branch":"ordinary_fill","update_ids":[]}
            after=w.propose(snap,q,baseline,diag,counter)
            assert w.covers(after.citations,baseline.citations)
            assert len(after.citations)==2 and after.input_tokens<=w.CAP
            assert after.citations[1].span.end<len(rows[1].text)
            assert await memory.prepare_evidence(q,((after.citations,),),reader=reader,input_budget=w.CAP)==after
            assert not runtime.receipts
            await memory.forget(memory_ids=["b"],erase=True)
            gone=await memory.prepare_evidence(q,((after.citations,),),reader=reader,input_budget=w.CAP)
            assert gone.status=="missing_premise" and not gone.citations
            assert not runtime.receipts
    asyncio.run(run())
