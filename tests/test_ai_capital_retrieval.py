import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _ai_capital_rag as rag
import _ai_capital_retrieval as retrieval
from _rag_fakes import FakeEmbedder


def _index(tmp_path, sources):
    e = FakeEmbedder()
    for sid, kind, texts in sources:
        rag.replace_source(sid, [{"source_kind": kind, "title": sid, "text": t} for t in texts], e, tmp_path)
    return retrieval.Index.load(tmp_path, e)


def test_tokenize_keeps_hyphenated_terms_and_drops_stopwords():
    assert retrieval.tokenize("The direct-to-chip CDU is 1.5x") == ["direct-to-chip", "cdu", "1.5x"]


def test_bm25_prefers_exact_term():
    bm = retrieval.BM25(["cdu market share vertiv", "chiller towers facility", "immersion fluid"])
    s = bm.scores("cdu share")
    assert s.argmax() == 0 and s[1] == 0


def test_rrf_rewards_agreement():
    fused = retrieval.rrf_fuse([[1, 2, 3], [3, 1, 4]])
    assert max(fused, key=fused.get) == 1
    assert fused[3] > fused[2] and 4 in fused


def test_search_finds_relevant_chunk(tmp_path):
    idx = _index(tmp_path, [
        ("p1", "paper", ["coolant distribution units cdu vertiv market", "rack power density kw"]),
        ("p2", "paper", ["immersion cooling dielectric fluid tanks"]),
    ])
    hits = idx.search("immersion dielectric fluid", k=2)
    assert hits[0]["source_id"] == "p2" and hits[0]["text"].startswith("immersion")
    assert hits[0]["dense_rank"] is not None and hits[0]["sparse_rank"] is not None


def test_query_embedded_as_query(tmp_path):
    idx = _index(tmp_path, [("p1", "paper", ["a b c"])])
    idx.search("a")
    assert idx.embedder.calls[-1] == (["a"], True)


def test_per_source_cap_spreads_across_papers(tmp_path):
    idx = _index(tmp_path, [
        ("big", "paper", [f"liquid cooling cold plate part {i}" for i in range(6)]),
        ("small", "paper", ["liquid cooling cold plate overview"]),
    ])
    hits = idx.search("liquid cooling cold plate", k=4, max_per_source=2)
    sources = [h["source_id"] for h in hits]
    assert sources.count("big") == 2 and "small" in sources


def test_kind_filter_and_empty_store(tmp_path):
    assert retrieval.Index.load(tmp_path, FakeEmbedder()).search("x") == []
    idx = _index(tmp_path, [("p1", "paper", ["vertiv cdu"]), ("news:VRT", "news", ["vertiv cdu order"])])
    assert {h["source_kind"] for h in idx.search("vertiv cdu", kinds=("news",))} == {"news"}
    assert idx.search("vertiv", kinds=("doc",)) == []
