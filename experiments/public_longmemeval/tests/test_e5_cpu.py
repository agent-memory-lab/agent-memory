"""Pure contract tests plus optional NumPy-backed fake ONNX execution."""
import asyncio
from collections import Counter
from types import SimpleNamespace
from dataclasses import dataclass, replace
import unittest

from experiments.public_longmemeval.e5_cpu import E5CPU, token_segments, DIMENSIONS, MAX_TOKENS, rank_only_candidates


class FakeTokenizer:
    def encode(self,text,add_special_tokens=False):
        prefix,_,body=text.partition(": ")
        prefix_ids=[10 if prefix=="query" else 11,12]
        ids=prefix_ids+[100+int(t) for t in body.split()]
        return SimpleNamespace(ids=[1,*ids,2] if add_special_tokens else ids)
    def token_to_id(self,name):
        return {"[CLS]":1,"[SEP]":2,"[PAD]":0}[name]


class SegmentTests(unittest.TestCase):
    def test_no_body_ids_lost_or_duplicated(self):
        for n in (1,507,508,509,1016,1017,8128):
            with self.subTest(n=n):
                spans=token_segments(FakeTokenizer()," ".join(map(str,range(n))),role="passage")
                self.assertTrue(all(len(ids)<=MAX_TOKENS for ids,_ in spans))
                self.assertEqual([x for ids,_ in spans for x in ids[3:-1]],list(range(100,100+n)))
                self.assertEqual(sum(w for _,w in spans),n)
                self.assertTrue(all(ids[:3]==(1,11,12) and ids[-1]==2 for ids,_ in spans))
    def test_overflow_and_invalid_inputs_fail(self):
        for role,n in (("query",509),("passage",8129),("bad",1)):
            with self.subTest(role=role,n=n),self.assertRaises(ValueError):
                token_segments(FakeTokenizer()," ".join(map(str,range(n))),role=role)
        with self.assertRaises(ValueError):
            token_segments(FakeTokenizer(),"",role="query")
    def test_role_prefix(self):
        self.assertEqual(token_segments(FakeTokenizer(),"0",role="query"),(((1,10,12,100,2),1),))


class FakeSession:
    def get_inputs(self):
        return [SimpleNamespace(name=x) for x in ("input_ids","attention_mask","token_type_ids")]
    def get_outputs(self):
        return [SimpleNamespace(name="last_hidden_state")]
    def run(self,outputs,feed):
        import numpy as np
        shape=(*feed["input_ids"].shape,DIMENSIONS)
        hidden=np.zeros(shape,dtype=np.float32)
        hidden[:,:,0]=1
        hidden[:,:,1]=feed["input_ids"]
        # Padding must not affect any vector even with large hidden states.
        hidden[feed["attention_mask"]==0]=999
        return [hidden]


class FakeRuntimeTests(unittest.TestCase):
    def test_pooling_accounting_and_order(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("optional NumPy not installed")
        provider=E5CPU.__new__(E5CPU)
        provider._np=np;provider.tokenizer=FakeTokenizer();provider.session=FakeSession();provider.stats=Counter()
        docs=(" ".join(map(str,range(509))),"8")
        vectors=asyncio.run(provider.embed_for_retrieval("0",docs))
        self.assertEqual(len(vectors),3)
        self.assertTrue(np.allclose(np.linalg.norm(vectors,axis=1),1))
        self.assertEqual(provider.stats["embedding_requests"],1)
        self.assertEqual(provider.stats["inputs"],3)
        self.assertEqual(provider.stats["split_inputs"],1)
        self.assertEqual(provider.stats["segments"],4)
        self.assertEqual(provider.stats["model_calls"],1)
        self.assertEqual(provider.stats["body_tokens"],511)
        self.assertEqual(provider.stats["model_tokens"],527)
        self.assertEqual(provider.stats["padded_tokens"],2048)
        expected=np.array([1,(1+10+12+100+2)/5])
        self.assertTrue(np.allclose(vectors[0][:2],expected/np.linalg.norm(expected)))
        self.assertNotEqual(vectors[0],vectors[2])

@dataclass(frozen=True)
class Evidence:
    id: str
    kind: str
    text: str
    occurred_at: str
    score: float
    metadata: dict


class RankOnlyTests(unittest.TestCase):
    def setUp(self):
        self.a = Evidence("a", "event", "alpha", "2024-01-01", .02, {"source_revision":"1"})
        self.b = Evidence("b", "event", "beta", "2024-01-02", .01, {"source_revision":"2"})

    def test_semantic_metadata_cannot_change_packing_policy(self):
        ranked = (replace(self.b, score=.03, metadata={"semantic_score":.9}), self.a)
        result = rank_only_candidates((self.a,self.b), ranked, lambda item:item.id)
        self.assertEqual(result, (replace(self.b,score=.03),self.a))
        self.assertNotIn("semantic_score",result[0].metadata)

    def test_membership_and_body_changes_fail_closed(self):
        invalid = ((self.a,), (self.a,self.a), (self.a,replace(self.b,id="c")),
                   (self.a,replace(self.b,text="other")), (self.a,replace(self.b,score=float("nan"))))
        for ranked in invalid:
            with self.subTest(ranked=ranked), self.assertRaises(ValueError):
                rank_only_candidates((self.a,self.b),ranked,lambda item:item.id)


if __name__=="__main__": unittest.main()
