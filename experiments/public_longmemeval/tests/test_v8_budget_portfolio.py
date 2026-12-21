import asyncio
from fractions import Fraction
import json

from agent_memory.retrieval.evidence import SourceEvidence
from agent_memory.retrieval.minimum_evidence import minimum_evidence
from experiments.public_longmemeval import v8_budget_portfolio as p

w=p.w

def test_balance_requires_both_clauses_and_ignores_duplicate_support():
    groups=({"kayak"},{"paint"})
    weights={"kayak":2,"paint":5}
    assert p.balance(groups,{"kayak"},weights)==(0,1)
    assert p.balance(groups,{"kayak","paint"},weights)==(1,2)
    assert p.balance(({"kayak","paint"},),{"paint"},weights)==(Fraction(5,7),Fraction(5,7))

def test_exact_portfolio_replaces_large_redundant_turn_without_losing_source_identity(tmp_path):
    async def run():
        q="Compare kayaking and painting"
        rows=[
            w.src.BlindSession("a","2025-01-01T00:00:00+00:00",
                               "user: Kayaking "+"lake "*45+"water."),
            w.src.BlindSession("b","2025-01-02T00:00:00+00:00",
                               "user: Kayaking on a lake."),
            w.src.BlindSession("c","2025-01-03T00:00:00+00:00",
                               "user: Painting scenery outdoors."),
        ]
        scope=w.src.MemoryScope("development",session_id="portfolio-test")
        db=tmp_path/"test.db"
        pipe=w.plan.EnvelopePool(await w.src.seed(db,scope,q,rows))
        pipe.arm="envelope"
        def count(s):
            return sum(len(e["text"]) for e in json.loads(s)["evidence"])
        async with w.src.AgentMemory.local(db,scope=scope,recall_pipeline=pipe,
                                           limits=w.src.CANDIDATE_LIMITS) as memory:
            _,bundle,_=await memory._evidence_candidates(q)
            snap=w.plan.snapshot_delivery_bundle(bundle)
            a=SourceEvidence.from_quote("a",rows[0].text)
            baseline=minimum_evidence(snap,q,(((a,),),),count_input=count,
                                      input_budget=p.CAP,item_limit=w.src.DEPTH)
            assert baseline.status=="covered"
            diag={"branch":"ordinary_fill","update_ids":[]}
            after=p.propose(snap,q,baseline,diag,count)
            assert {r.source_id for r in after.citations}=={"b","c"}
            assert after.input_tokens<=p.CAP
            assert diag["portfolio_trials"]<=255 and diag["portfolio_feasible"]>0
            assert set(after.citations)=={SourceEvidence.from_quote(r.source_id,r.text) for r in rows[1:]}
            assert p.propose(snap,q,after,{"branch":"ordinary_fill","update_ids":[]},count)==after
            assert p.propose(snap,q,baseline,{"branch":"ordinary_fill","update_ids":["c"]},count)==baseline
            assert p.propose(snap,q,baseline,{"branch":"dependent_all","update_ids":[]},count)==baseline
            runtime,reader=w.native.bind(lambda s:len(s.split()))
            await memory.forget(memory_ids=["c"],erase=True)
            gone=await memory.prepare_evidence(q,((after.citations,),),reader=reader,input_budget=p.CAP)
            assert gone.status=="missing_premise" and not gone.citations
            assert not runtime.receipts
    asyncio.run(run())
