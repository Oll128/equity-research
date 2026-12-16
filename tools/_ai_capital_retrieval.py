"""
Hybrid retrieval over the AI Physical Capital RAG store.

search() ranks chunks two ways and fuses them with Reciprocal Rank Fusion:
  - dense: cosine similarity of local embeddings (catches paraphrase —
    "direct-to-chip" vs "cold plate");
  - sparse: Okapi BM25 over chunk text (catches exact terms — "CDU", "PUE", tickers).
A per-source cap stops one long paper from filling every slot, so the
outlook compares across papers.
"""

import math
import re
from collections import Counter

import numpy as np

import _ai_capital_rag as rag
import _ai_capital_store as store

RRF_K = 60
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[-.][a-z0-9]+)*")
_STOPWORDS = frozenset(
    "a an and are as at be by for from has in is it its of on or that the this to was were will with".split())


def tokenize(text):
    return [t for t in _TOKEN_RE.findall(text.lower()) if t not in _STOPWORDS]


class BM25:
    def __init__(self, docs, k1=1.5, b=0.75):
        self.k1, self.b = k1, b
        self.tfs = [Counter(tokenize(d)) for d in docs]
        self.lens = [sum(tf.values()) for tf in self.tfs]
        self.avgdl = (sum(self.lens) / len(self.lens)) if self.lens else 0.0
        df = Counter()
        for tf in self.tfs:
            df.update(tf.keys())
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query):
        q = tokenize(query)
        out = np.zeros(len(self.tfs), dtype=np.float64)
        if not q or not self.avgdl:
            return out
        for i, tf in enumerate(self.tfs):
            norm = self.k1 * (1 - self.b + self.b * self.lens[i] / self.avgdl)
            s = 0.0
            for t in q:
                f = tf.get(t)
                if f:
                    s += self.idf[t] * f * (self.k1 + 1) / (f + norm)
            out[i] = s
        return out


def rrf_fuse(rankings, k=RRF_K):
    """rankings: lists of indices, best first. Returns {index: fused score}."""
    fused = {}
    for ranking in rankings:
        for rank, idx in enumerate(ranking):
            fused[idx] = fused.get(idx, 0.0) + 1.0 / (k + rank + 1)
    return fused


class Index:
    """Chunks + embeddings + BM25, loaded once and queried many times."""

    def __init__(self, chunks, embeddings, embedder):
        self.chunks = chunks
        self.embeddings = embeddings
        self.embedder = embedder
        self.bm25 = BM25([c["embed_text"] for c in chunks])

    @classmethod
    def load(cls, root=store.DATA_ROOT, embedder=None):
        chunks, emb, _ = rag.load(root)
        return cls(chunks, emb, embedder or rag.default_embedder())

    def search(self, query, k=8, kinds=None, max_per_source=3, pool=50):
        """Top-k chunks for `query` as dicts (chunk fields + score, dense_rank, sparse_rank)."""
        if not self.chunks:
            return []
        allowed = [i for i, c in enumerate(self.chunks) if kinds is None or c["source_kind"] in kinds]
        if not allowed:
            return []
        allowed_arr = np.array(allowed)

        qv = rag._normalise(self.embedder([query], is_query=True))[0]
        dense = self.embeddings[allowed_arr] @ qv
        dense_rank = [int(allowed_arr[i]) for i in np.argsort(-dense)[:pool]]

        sparse = self.bm25.scores(query)[allowed_arr]
        order = [i for i in np.argsort(-sparse)[:pool] if sparse[i] > 0]
        sparse_rank = [int(allowed_arr[i]) for i in order]

        fused = rrf_fuse([dense_rank, sparse_rank])
        dpos = {idx: r for r, idx in enumerate(dense_rank)}
        spos = {idx: r for r, idx in enumerate(sparse_rank)}
        results, per_source = [], Counter()
        for idx in sorted(fused, key=lambda i: (-fused[i], i)):
            c = self.chunks[idx]
            if max_per_source and per_source[c["source_id"]] >= max_per_source:
                continue
            per_source[c["source_id"]] += 1
            results.append(dict(c, score=round(fused[idx], 6),
                                dense_rank=dpos.get(idx), sparse_rank=spos.get(idx)))
            if len(results) >= k:
                break
        return results


def search(query, root=store.DATA_ROOT, embedder=None, **kwargs):
    """One-off convenience search (loads the store each call)."""
    return Index.load(root, embedder).search(query, **kwargs)
