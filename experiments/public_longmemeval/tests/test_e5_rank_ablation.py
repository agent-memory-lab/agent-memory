"""Offline accounting and real native rank-only port smoke (fake vectors)."""
import asyncio
from pathlib import Path
import tempfile
import unittest

from experiments.public_longmemeval import e5_rank_ablation as e5
from experiments.public_longmemeval import development_retrieval as dev


class Accounting(unittest.TestCase):
    def test_counter_reset_or_impossible_counts_fail(self):
        s = dict(zip(e5.STATS,(1,3,1,4,511,1,527,2048,.1),strict=True))
        e5.validate_stats(s)
        for key,bad in (("model_calls",0),("model_tokens",510),("padded_tokens",2049),
                        ("split_inputs",4),("encoder_seconds",float("nan")),("segments",True)):
            with self.subTest(key=key),self.assertRaises(ValueError):
                e5.validate_stats({**s,key:bad})
        with self.assertRaises(ValueError):
            e5.stats_delta(s,{})

    def test_canonical_candidate_spans_are_order_independent_not_set_only(self):
        a={"x":[[2,4],[0,2]],"y":[[0,3]]}
        self.assertEqual(e5.canonical(a),e5.canonical({"y":[(0,3)],"x":[(0,2),(2,4)]}))
        self.assertNotEqual(e5.canonical(a),e5.canonical({"x":[[0,4]],"y":[[0,3]]}))

    def test_quality_gate_does_not_accept_quality_regression(self):
        baseline={"labelled_turn_full_fraction":.80,"all_labelled_turns_full":.70,"session_recall@10":.92,"query_p95_s":1.}
        arms={e5.ARMS[0]:{**baseline,"labelled_turn_full_fraction":.81},e5.ARMS[1]:baseline,
              e5.ARMS[2]:{**baseline,"labelled_turn_full_fraction":.83,"query_p95_s":2.}}
        self.assertTrue(e5.quality_gate(arms)["passed"])
        for key,value in (("labelled_turn_full_fraction",.82),("session_recall@10",.91),("all_labelled_turns_full",.69)):
            changed={**arms,e5.ARMS[2]:{**arms[e5.ARMS[2]],key:value}}
            self.assertFalse(e5.quality_gate(changed)["passed"])

    def test_real_candidate_evidence_not_changed_by_rank_adapter(self):
        from collections import Counter
        from experiments.public_longmemeval.e5_cpu import RankOnlyE5Reranker
        from agent_memory.domain import MemoryItem, MemoryKind, MemoryQuery, MemoryScope
        from agent_memory.providers import ReciprocalRankFusionReranker
        from datetime import datetime, timezone
        class Fake:
            async def embed_for_retrieval(self,q,docs):
                return [[1.,0.],*([1.,0.] if "cat" in d else [0.,1.] for d in docs)]
        now=datetime(2025,1,1,tzinfo=timezone.utc)
        q=MemoryQuery(MemoryScope("test"),"purr",limit=2,token_budget=256)
        cs=(MemoryItem("a",MemoryKind.EVENT,"a train",.8,now,{}),
            MemoryItem("b",MemoryKind.EVENT,"a cat",.7,now,{}))
        rrf=asyncio.run(ReciprocalRankFusionReranker().rerank(q,cs))
        rank=asyncio.run(RankOnlyE5Reranker(Fake()).rerank(q,cs))
        self.assertEqual({v.id:(v.text,v.metadata) for v in rrf},{v.id:(v.text,v.metadata) for v in rank})
        self.assertEqual(rank[0].id,"b")


if __name__=="__main__": unittest.main()
