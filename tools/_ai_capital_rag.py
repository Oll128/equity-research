"""
Chunk + vector store for the AI Physical Capital Research Paper RAG assistant.

Everything lives under data/ai_capital/rag/ (gitignored):

    rag/chunks.jsonl     one row per chunk:
                         chunk_id, source_kind (paper|doc|news), source_id, title,
                         heading_path, pages, text, embed_text, url, publisher_tier
    rag/embeddings.npy   float32, L2-normalised, row i ↔ chunks.jsonl line i
    rag/rag_meta.json    embedding model + dim; a model change forces a re-embed

Embedding is local and free (sentence-transformers, BAAI/bge-small-en-v1.5,
downloaded once from HuggingFace). The embedder is injectable so tests never
load a model: any callable `embedder(texts, is_query=False) -> np.ndarray`.
"""

import json
import os
import threading
from pathlib import Path

import numpy as np

import _ai_capital_store as store

RAG_DIRNAME = "rag"
EMBED_MODEL = "BAAI/bge-small-en-v1.5"
# bge models expect this instruction on queries (not on passages).
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
SOURCE_KINDS = ("paper", "doc", "news")

# Upload threads, the CLI and the outlook builder all rewrite the store.
_RAG_LOCK = threading.Lock()


def rag_dir(root=store.DATA_ROOT):
    return Path(root) / RAG_DIRNAME


# ---------- embedder ----------

class SentenceTransformerEmbedder:
    """Lazy wrapper so importing this module never loads torch."""

    def __init__(self, model_name=EMBED_MODEL):
        self.model_name = model_name
        self._model = None

    def __call__(self, texts, is_query=False):
        if self._model is None:
            from sentence_transformers import SentenceTransformer
            self._model = SentenceTransformer(self.model_name)
        if is_query:
            texts = [QUERY_PREFIX + t for t in texts]
        vecs = self._model.encode(list(texts), normalize_embeddings=True, show_progress_bar=False)
        return np.asarray(vecs, dtype=np.float32)


_DEFAULT_EMBEDDER = None


def default_embedder():
    global _DEFAULT_EMBEDDER
    if _DEFAULT_EMBEDDER is None:
        _DEFAULT_EMBEDDER = SentenceTransformerEmbedder()
    return _DEFAULT_EMBEDDER


def _normalise(vecs):
    vecs = np.asarray(vecs, dtype=np.float32)
    if vecs.ndim == 1:
        vecs = vecs[None, :]
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return vecs / norms


def _model_name(embedder):
    return getattr(embedder, "model_name", type(embedder).__name__)


# ---------- load / save ----------

def load(root=store.DATA_ROOT):
    """Return (chunks, embeddings, meta). Empty store → ([], (0, 0) array, {})."""
    d = rag_dir(root)
    chunks_path, emb_path, meta_path = d / "chunks.jsonl", d / "embeddings.npy", d / "rag_meta.json"
    if not chunks_path.exists():
        return [], np.zeros((0, 0), dtype=np.float32), {}
    with open(chunks_path, encoding="utf-8") as f:
        chunks = [json.loads(line) for line in f if line.strip()]
    emb = np.load(emb_path) if emb_path.exists() else np.zeros((0, 0), dtype=np.float32)
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    if len(chunks) != len(emb):
        raise RuntimeError(f"RAG store is inconsistent ({len(chunks)} chunks vs {len(emb)} embeddings) — "
                           "run `python tools/ingest_paper.py --reindex-all`.")
    return chunks, emb, meta


def _save(chunks, emb, meta, root):
    d = rag_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    tag = threading.get_ident()
    emb_tmp = d / f"embeddings.{tag}.tmp.npy"
    np.save(emb_tmp, np.asarray(emb, dtype=np.float32))
    store._atomic_write(d / "chunks.jsonl", "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in chunks))
    os.replace(emb_tmp, d / "embeddings.npy")
    store._write_json(d / "rag_meta.json", meta)


def replace_source(source_id, new_chunks, embedder, root=store.DATA_ROOT):
    """Drop every chunk of `source_id`, then add `new_chunks` (embedded with `embedder`).

    Each new chunk needs at least: source_kind, title, text. `embed_text`
    defaults to `text`; chunk_id defaults to "<source_id>:c<n>".
    """
    prepared = []
    for n, c in enumerate(new_chunks):
        if c.get("source_kind") not in SOURCE_KINDS:
            raise ValueError(f"Unknown source_kind: {c.get('source_kind')!r}")
        row = {
            "chunk_id": c.get("chunk_id") or f"{source_id}:c{n}",
            "source_kind": c["source_kind"],
            "source_id": source_id,
            "title": c.get("title") or source_id,
            "heading_path": list(c.get("heading_path") or []),
            "pages": sorted({int(p) for p in (c.get("pages") or [])}),
            "text": c["text"],
            "embed_text": c.get("embed_text") or c["text"],
            "url": c.get("url"),
            "publisher_tier": c.get("publisher_tier"),
        }
        prepared.append(row)
    new_emb = _normalise(embedder([r["embed_text"] for r in prepared])) if prepared else None

    with _RAG_LOCK:
        chunks, emb, meta = load(root)
        model = _model_name(embedder)
        if chunks and meta.get("model") and meta["model"] != model:
            raise RuntimeError(f"RAG store was embedded with {meta['model']}, not {model} — "
                               "run `python tools/ingest_paper.py --reindex-all`.")
        keep = [i for i, c in enumerate(chunks) if c["source_id"] != source_id]
        chunks = [chunks[i] for i in keep] + prepared
        parts = [emb[keep]] if keep else []
        if new_emb is not None:
            parts.append(new_emb)
        emb = np.vstack(parts) if parts else np.zeros((0, 0), dtype=np.float32)
        meta = {"model": model, "dim": int(emb.shape[1]) if emb.size else meta.get("dim"),
                "chunks": len(chunks)}
        _save(chunks, emb, meta, root)
    return prepared


def remove_source(source_id, root=store.DATA_ROOT):
    with _RAG_LOCK:
        chunks, emb, meta = load(root)
        keep = [i for i, c in enumerate(chunks) if c["source_id"] != source_id]
        if len(keep) == len(chunks):
            return 0
        removed = len(chunks) - len(keep)
        new_emb = emb[keep] if keep else np.zeros((0, 0), dtype=np.float32)
        _save([chunks[i] for i in keep], new_emb, dict(meta, chunks=len(keep)), root)
        return removed


def remove_kind(source_kind, root=store.DATA_ROOT):
    """Remove every chunk of one kind (news is rebuilt wholesale each run)."""
    with _RAG_LOCK:
        chunks, emb, meta = load(root)
        keep = [i for i, c in enumerate(chunks) if c["source_kind"] != source_kind]
        if len(keep) == len(chunks):
            return 0
        removed = len(chunks) - len(keep)
        new_emb = emb[keep] if keep else np.zeros((0, 0), dtype=np.float32)
        _save([chunks[i] for i in keep], new_emb, dict(meta, chunks=len(keep)), root)
        return removed


def stats(root=store.DATA_ROOT):
    chunks, _, meta = load(root)
    by_kind = {k: 0 for k in SOURCE_KINDS}
    for c in chunks:
        by_kind[c["source_kind"]] = by_kind.get(c["source_kind"], 0) + 1
    return {"model": meta.get("model"), "chunks": len(chunks), "by_kind": by_kind}
