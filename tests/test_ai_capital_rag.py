import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _ai_capital_rag as rag
from _rag_fakes import FakeEmbedder


def _chunks(texts, kind="paper"):
    return [{"source_kind": kind, "title": "T", "text": t} for t in texts]


def test_empty_store_loads(tmp_path):
    chunks, emb, meta = rag.load(tmp_path)
    assert chunks == [] and emb.shape[0] == 0 and meta == {}


def test_add_chunks_aligned_and_normalised(tmp_path):
    e = FakeEmbedder()
    rag.replace_source("p1", _chunks(["cold plate cooling", "cdu market share"]), e, tmp_path)
    chunks, emb, meta = rag.load(tmp_path)
    assert [c["chunk_id"] for c in chunks] == ["p1:c0", "p1:c1"]
    assert emb.shape == (2, 64)
    assert np.allclose(np.linalg.norm(emb, axis=1), 1.0)
    assert meta["model"] == "fake-bow" and meta["chunks"] == 2


def test_replace_source_swaps_only_that_source(tmp_path):
    e = FakeEmbedder()
    rag.replace_source("p1", _chunks(["a b", "c d"]), e, tmp_path)
    rag.replace_source("p2", _chunks(["e f"]), e, tmp_path)
    rag.replace_source("p1", _chunks(["g h"]), e, tmp_path)
    chunks, emb, _ = rag.load(tmp_path)
    assert [(c["source_id"], c["text"]) for c in chunks] == [("p2", "e f"), ("p1", "g h")]
    assert emb.shape[0] == 2
    # row alignment: the stored vector for "g h" is the embedding of its embed_text
    expected = rag._normalise(e(["g h"]))[0]
    assert np.allclose(emb[1], expected)


def test_remove_source_and_kind(tmp_path):
    e = FakeEmbedder()
    rag.replace_source("p1", _chunks(["a"]), e, tmp_path)
    rag.replace_source("news:VRT", _chunks(["vrt headline"], kind="news"), e, tmp_path)
    assert rag.remove_kind("news", tmp_path) == 1
    assert rag.remove_source("p1", tmp_path) == 1
    assert rag.remove_source("p1", tmp_path) == 0
    assert rag.load(tmp_path)[0] == []


def test_model_change_is_refused(tmp_path):
    rag.replace_source("p1", _chunks(["a"]), FakeEmbedder(), tmp_path)

    class Other(FakeEmbedder):
        model_name = "other-model"
    with pytest.raises(RuntimeError, match="reindex-all"):
        rag.replace_source("p2", _chunks(["b"]), Other(), tmp_path)


def test_unknown_kind_rejected(tmp_path):
    with pytest.raises(ValueError):
        rag.replace_source("x", _chunks(["a"], kind="tweet"), FakeEmbedder(), tmp_path)


def test_inconsistent_store_detected(tmp_path):
    rag.replace_source("p1", _chunks(["a", "b"]), FakeEmbedder(), tmp_path)
    np.save(rag.rag_dir(tmp_path) / "embeddings.npy", np.zeros((1, 64), dtype=np.float32))
    with pytest.raises(RuntimeError, match="inconsistent"):
        rag.load(tmp_path)


def test_stats(tmp_path):
    e = FakeEmbedder()
    rag.replace_source("p1", _chunks(["a", "b"]), e, tmp_path)
    rag.replace_source("d1", _chunks(["c"], kind="doc"), e, tmp_path)
    s = rag.stats(tmp_path)
    assert s["chunks"] == 3 and s["by_kind"] == {"paper": 2, "doc": 1, "news": 0}
