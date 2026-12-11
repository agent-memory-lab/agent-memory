"""Experimental offline E5 adapter; no network, persistence or paid endpoints.

Caller must provision the pinned public files on an authorized CPU runner.
Never silently truncate. Long passages use repeated prefix and token-weighted
aggregation of normalized segment vectors. This is an experimental extension
of the published E5 inference recipe, not an official benchmark protocol.
"""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
from pathlib import Path
from time import perf_counter

MODEL_REVISION = "dca8b1a9dae0d4575df2bf423a5edb485a431236"
MODEL_SHA256 = "4b8205be2a3c5fc53c6534d76a2012064f7309c162b806f2889c6ec8ec4fdcba"
MODEL_ID = "intfloat/e5-small-v2"
DIMENSIONS = 384
MAX_TOKENS = 512
BATCH_SIZE = 8
MAX_SEGMENTS_PER_INPUT = 16


def token_segments(tokenizer, text, *, role):
    """Return exact token-ID segments and weights; no dropped body IDs."""
    if role not in {"query", "passage"} or not isinstance(text, str) or not text.strip():
        raise ValueError("nonempty text and explicit retrieval role required")
    prefix = role + ": "
    prefix_ids = tuple(tokenizer.encode(prefix, add_special_tokens=False).ids)
    ids = tuple(tokenizer.encode(prefix + text, add_special_tokens=False).ids)
    if not prefix_ids or ids[:len(prefix_ids)] != prefix_ids:
        raise ValueError("unexpected tokenizer prefix boundary")
    body = ids[len(prefix_ids):]
    cls, sep = (tokenizer.token_to_id(name) for name in ("[CLS]", "[SEP]"))
    if cls is None or sep is None or not body:
        raise ValueError("empty body or missing special token")
    capacity = MAX_TOKENS - len(prefix_ids) - 2
    if capacity <= 0:
        raise ValueError("invalid prefix capacity")
    if len(body) > capacity * MAX_SEGMENTS_PER_INPUT:
        raise ValueError("input exceeds bounded non-truncating encoder contract")
    if role == "query" and len(body) > capacity:
        raise ValueError("query exceeds E5 context; no silent query truncation")
    return tuple(((cls, *prefix_ids, *body[start:start+capacity], sep),
                  len(body[start:start+capacity])) for start in range(0,len(body),capacity))


def normalize_rows(np, values):
    norms = np.linalg.norm(values, axis=1, keepdims=True)
    if not np.isfinite(values).all() or not np.isfinite(norms).all() or (norms <= 0).any():
        raise ValueError("invalid model vectors")
    return values / norms


class E5CPU:
    """Implements the existing asymmetric RetrievalEmbeddingProvider port."""
    dimensions = DIMENSIONS

    def __init__(self, model_dir: Path):
        import numpy as np
        import onnxruntime as ort
        import tokenizers
        model = Path(model_dir) / "model.onnx"
        tokenizer_file = Path(model_dir) / "tokenizer.json"
        with model.open("rb") as stream:
            digest = sha256()
            for chunk in iter(lambda: stream.read(1024*1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != MODEL_SHA256:
            raise ValueError("unexpected model SHA256")
        self.tokenizer = tokenizers.Tokenizer.from_file(str(tokenizer_file))
        self.tokenizer.no_truncation()
        self.tokenizer.no_padding()
        # Verify the hand-built BERT framing against the pinned tokenizer's
        # actual postprocessor on a short input before using token segments.
        ids, _ = token_segments(self.tokenizer,"memory",role="query")[0]
        if tuple(self.tokenizer.encode("query: memory",add_special_tokens=True).ids) != ids:
            raise ValueError("unexpected BERT postprocessor")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(model), sess_options=options,
                                           providers=["CPUExecutionProvider"])
        if self.session.get_providers() != ["CPUExecutionProvider"]:
            raise ValueError("unexpected execution provider")
        self._np = np
        self.stats = Counter()
        self.manifest = {"model_id":MODEL_ID,"revision":MODEL_REVISION,"model_sha256":MODEL_SHA256,
            "tokenizer_sha256":sha256(tokenizer_file.read_bytes()).hexdigest(),"dimensions":DIMENSIONS,
            "max_tokens":MAX_TOKENS,"batch_size":BATCH_SIZE,"threads":2,
            "runtime":ort.__version__,"tokenizers":tokenizers.__version__,"numpy":np.__version__,
            "aggregation":"attention-mask-mean-l2/token-weighted-segments/1","provider":"CPUExecutionProvider"}

    async def embed_for_retrieval(self, query, documents):
        self.stats["embedding_requests"] += 1
        return self._encode((("query",query), *(("passage",doc) for doc in documents)))

    async def embed(self, texts):
        # Explicitly symmetric fallback, not used by asymmetric reranking.
        self.stats["embedding_requests"] += 1
        return self._encode(tuple(("query",text) for text in texts))

    def _encode(self, inputs):
        np = self._np
        started=perf_counter()
        if not inputs:
            raise ValueError("empty embedding request")
        jobs=[]
        for i,(role,text) in enumerate(inputs):
            segments=token_segments(self.tokenizer,text,role=role)
            self.stats["inputs"] += 1
            self.stats["split_inputs"] += int(len(segments)>1)
            for ids,weight in segments:
                jobs.append((i,ids,weight))
                self.stats["body_tokens"] += weight
        totals=np.zeros((len(inputs),DIMENSIONS),dtype=np.float64)
        pad=self.tokenizer.token_to_id("[PAD]")
        if pad is None:
            raise ValueError("missing padding token")
        names={x.name for x in self.session.get_inputs()}
        if not {"input_ids","attention_mask"} <= names <= {"input_ids","attention_mask","token_type_ids"}:
            raise ValueError("unexpected ONNX input signature")
        if "last_hidden_state" not in {x.name for x in self.session.get_outputs()}:
            raise ValueError("expected token-level last_hidden_state")
        for start in range(0,len(jobs),BATCH_SIZE):
            batch=jobs[start:start+BATCH_SIZE]
            width=max(len(ids) for _,ids,_ in batch)
            token_ids=np.full((len(batch),width),pad,dtype=np.int64)
            mask=np.zeros_like(token_ids)
            for j,(_,ids,_) in enumerate(batch):
                token_ids[j,:len(ids)]=ids
                mask[j,:len(ids)]=1
            feed={"input_ids":token_ids,"attention_mask":mask}
            if "token_type_ids" in names:
                feed["token_type_ids"]=np.zeros_like(token_ids)
            self.stats["model_calls"] += 1
            self.stats["model_tokens"] += int(mask.sum())
            self.stats["padded_tokens"] += int(mask.size)
            self.stats["segments"] += len(batch)
            hidden,=self.session.run(["last_hidden_state"],feed)
            if hidden.shape != (len(batch),width,DIMENSIONS):
                raise ValueError("unexpected ONNX hidden-state shape")
            pooled=np.where(mask[:,:,None].astype(bool),hidden,0).sum(axis=1)/mask.sum(axis=1)[:,None]
            vectors=normalize_rows(np,pooled)
            for (owner,_,weight),vector in zip(batch,vectors,strict=True):
                totals[owner]+=weight*vector
        result=normalize_rows(np,totals).tolist()
        self.stats["encoder_seconds"] += perf_counter()-started
        return result


def rank_only_candidates(baseline, ranked, identity):
    """Change rank order/score only; retain exact baseline evidence and metadata.

    Native packing treats semantic_score metadata as a policy signal. Removing
    that confound here is deliberate: this experimental arm tests rank changes,
    not a second, implicitly altered packing policy.
    """
    from dataclasses import replace
    from math import isfinite

    baseline = tuple(baseline)
    ranked = tuple(ranked)
    original = {identity(item): item for item in baseline}
    ordered_ids = tuple(identity(item) for item in ranked)
    if (len(original) != len(baseline) or len(ordered_ids) != len(set(ordered_ids))
            or set(ordered_ids) != set(original)):
        raise ValueError("reranker changed candidate membership")
    result = []
    for key, item in zip(ordered_ids, ranked, strict=True):
        old = original[key]
        if (item.text != old.text or item.kind != old.kind or item.id != old.id
                or item.occurred_at != old.occurred_at or not isfinite(item.score)):
            raise ValueError("reranker changed evidence or returned invalid score")
        result.append(replace(old, score=item.score))
    return tuple(result)


class RankOnlyE5Reranker:
    """Experiment-only reuse of production RRF/embedding rank fusion.

    The baseline is computed once per call. The actual provider is bounded to
    the existing 60-candidate public development budget and fails closed.
    No new retrieval route, citation, or authorized evidence can be introduced.
    """
    def __init__(self, provider):
        self.provider = provider

    async def rerank(self, query, candidates):
        from agent_memory.providers import EmbeddingReranker, ReciprocalRankFusionReranker
        from agent_memory.retrieval.candidate_identity import candidate_identity

        baseline = tuple(await ReciprocalRankFusionReranker().rerank(query, candidates))
        if len(baseline) > 60:
            raise ValueError("experiment candidate budget exceeded")

        class FixedBaseline:
            async def rerank(self, _query, _candidates):
                return baseline

        ranker = EmbeddingReranker(self.provider, fallback=FixedBaseline(),
            lexical_weight=0.35, semantic_weight=0.65, max_candidates=60, fail_open=False)
        ranked = await ranker.rerank(query, candidates)
        return rank_only_candidates(baseline, ranked, candidate_identity)
