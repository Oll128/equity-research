import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _ai_capital_rag as rag
import _ai_capital_retrieval as retrieval
import build_cooling_outlook as bo
from _rag_fakes import FakeClient, FakeEmbedder, outlook_json


def _seed(root, news=True):
    e = FakeEmbedder()
    rag.replace_source("2026-10-14_aaaaaaaa", [
        {"source_kind": "paper", "title": "Paper A", "text": "cold plate direct-to-chip liquid cooling rack density kw",
         "heading_path": ["Outlook"], "pages": [3]},
        {"source_kind": "paper", "title": "Paper A", "text": "cdu coolant distribution units market share vertiv"},
    ], e, root)
    rag.replace_source("2026-10-14_bbbbbbbb", [
        {"source_kind": "paper", "title": "Paper B", "text": "immersion cooling dielectric fluid adoption barriers"},
    ], e, root)
    if news:
        rag.replace_source("news:VRT", [{"chunk_id": "news:VRT:0", "source_kind": "news", "title": "VRT — Reuters",
                                         "text": "Vertiv wins CDU order", "url": "https://r.com/a",
                                         "publisher_tier": 1}], e, root)
    return retrieval.Index.load(root, e)


def test_template_files_load_and_have_placeholders():
    prompt, schema, version = bo.load_template()
    for ph in ("{{AS_OF}}", "{{LAYERS}}", "{{TICKERS}}", "{{SOURCES}}", "{{SCHEMA}}", "{{EVIDENCE}}"):
        assert ph in prompt
    assert prompt.rstrip().endswith(">>>") and prompt.index("{{EVIDENCE}}") > prompt.index("{{SCHEMA}}")
    assert len(version) == 12 and schema["type"] == "object"


def test_queries_expand_per_layer():
    plan = json.loads(bo.QUERIES_PATH.read_text())
    u = bo._universe()
    qs = bo.expand_queries(plan, u)
    assert len(qs) == 4 * len(plan["layer_aspects"]) + len(plan["cross_cutting"])
    assert "{layer}" not in " ".join(qs) and "CDUs" in " ".join(qs)


def test_assign_refs_stable_and_per_kind():
    chunks = [
        {"source_kind": "paper", "source_id": "pa", "chunk_id": "pa:c7", "title": "A"},
        {"source_kind": "doc", "source_id": "da", "chunk_id": "da:c0", "title": "D"},
        {"source_kind": "paper", "source_id": "pb", "chunk_id": "pb:c2", "title": "B"},
        {"source_kind": "paper", "source_id": "pa", "chunk_id": "pa:c1", "title": "A"},
        {"source_kind": "news", "source_id": "news:VRT", "chunk_id": "news:VRT:0", "title": "N"},
    ]
    ev, sources = bo.assign_refs(chunks)
    assert [c["ref"] for c in ev] == ["P1:c7", "D1:c0", "P2:c2", "P1:c1", "N1"]
    assert [s["prefix"] for s in sources] == ["P1", "D1", "P2"]


def test_gather_evidence_includes_all_news_and_respects_budget(tmp_path):
    idx = _seed(tmp_path)
    plan = json.loads(bo.QUERIES_PATH.read_text())
    ev, sources = bo.gather_evidence(idx, plan, bo._universe())
    kinds = [c["source_kind"] for c in ev]
    assert kinds.count("news") == 1 and kinds.count("paper") == 3
    plan["max_evidence_chunks"] = 1
    ev, _ = bo.gather_evidence(idx, plan, bo._universe())
    assert sum(1 for c in ev if c["source_kind"] == "paper") == 1


def test_prompt_contains_cited_evidence(tmp_path):
    prep = bo.prepare(tmp_path, index=_seed(tmp_path))
    p = prep["prompt"]
    assert "Paper A — § Outlook, p.3\ncold plate direct-to-chip" in p
    assert "(publisher tier 1)" in p and "VRT (Vertiv Holdings Co)" in p
    assert "{{" not in p.split("Evidence pack:")[0]


def test_citation_guard_drops_unknown_refs():
    o = json.loads(outlook_json(refs=("P1:c0",), news_ref="N7", extra_ref="P5:c1"))
    warnings = bo.guard_citations(o, {"P1:c0", "N1"})
    assert o["executive_summary"][0]["refs"] == ["P1:c0"]
    assert o["news_check"] == []
    assert len(o["cross_paper"]["disagreements"][0]["positions"]) == 1
    assert any("P5:c1" in w for w in warnings) and any("N7" in w for w in warnings)
    assert any("P9:c9" in w for w in warnings)


def test_citation_guard_flags_uncited_claims():
    o = json.loads(outlook_json(refs=("P1:c0",)))
    warnings = bo.guard_citations(o, {"N1"})
    assert any(w.startswith("Uncited claim") for w in warnings)


def test_build_ok_saves_latest(tmp_path):
    idx = _seed(tmp_path)
    client = FakeClient([outlook_json(refs=("P1:c0",), news_ref="N1")])
    env = bo.build(tmp_path, client=client, index=idx)
    assert env["status"] == "ok", env["error"]
    assert env["evidence"]["N1"]["url"] == "https://r.com/a"
    assert env["evidence"]["P1:c0"]["location"] == "§ Outlook, p.3"
    assert "text" not in env["evidence"]["P1:c0"]
    assert bo.load_latest(tmp_path)["built_at"] == env["built_at"]
    assert len(client.calls) == 1
    assert any("P9:c9" in w for w in env["warnings"])


def test_build_retries_once_on_bad_json_then_fails_without_replacing_latest(tmp_path):
    idx = _seed(tmp_path)
    bo.build(tmp_path, client=FakeClient([outlook_json()]), index=idx)
    first = bo.load_latest(tmp_path)
    client = FakeClient(["not json", "still not json"])
    env = bo.build(tmp_path, client=client, index=idx)
    assert env["status"] == "failed" and len(client.calls) == 2 and env["raw_output"] == "still not json"
    assert bo.load_latest(tmp_path) == first
    assert len(list((tmp_path / "outlook").glob("2*.json"))) >= 1


def test_truncation_not_retried(tmp_path):
    client = FakeClient([("{", "max_tokens")])
    env = bo.build(tmp_path, client=client, index=_seed(tmp_path))
    assert env["status"] == "failed" and "truncated" in env["error"] and len(client.calls) == 1


def test_no_papers_means_no_claude_call(tmp_path):
    client = FakeClient([])
    env = bo.build(tmp_path, client=client, index=retrieval.Index.load(tmp_path, FakeEmbedder()))
    assert env["status"] == "failed" and "upload a paper" in env["error"] and client.calls == []
    assert bo.load_latest(tmp_path) is None


def test_refresh_indexes_library_and_news(tmp_path):
    import _ai_capital_store as store
    store.store_document("Pasted Vertiv note about CDUs.", title="Note", root=tmp_path)
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    (tmp / "ai_capital_stock_data_2026-10-13.json").write_text(json.dumps(
        {"stocks": {"VRT": {"news": [{"title": "Vertiv order", "publisher": "Reuters", "published": "d"}]}}}))
    bo.refresh_sources(tmp_path, FakeEmbedder(), tmp)
    assert rag.stats(tmp_path)["by_kind"] == {"paper": 0, "doc": 1, "news": 1}


def test_dry_run_makes_no_call(tmp_path, monkeypatch, capsys):
    idx = _seed(tmp_path)
    monkeypatch.setattr(bo.store, "DATA_ROOT", tmp_path)
    orig = bo.prepare
    monkeypatch.setattr(bo, "prepare", lambda root: orig(root, index=idx))
    monkeypatch.setattr(bo.synth, "_make_client", lambda: pytest.fail("Claude called on --dry-run"))
    assert bo.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "No Claude call made" in out and "P1: Paper A" in out



def test_gather_evidence_keeps_only_cooling_news(tmp_path):
    idx = _seed(tmp_path)
    rag.replace_source("news:MU", [{"chunk_id": "news:MU:0", "source_kind": "news", "title": "MU — Barrons",
                                    "text": "Micron memory prices"}], FakeEmbedder(), tmp_path)
    idx = retrieval.Index.load(tmp_path, FakeEmbedder())
    ev, _ = bo.gather_evidence(idx, json.loads(bo.QUERIES_PATH.read_text()), bo._universe())
    news = [c["source_id"] for c in ev if c["source_kind"] == "news"]
    assert news == ["news:VRT"]


def test_guard_drops_market_figures_without_valid_refs():
    out = {"market_figures": [
        {"label": "ok", "value": 1, "refs": ["P1:c0"]},
        {"label": "made up", "value": 2, "refs": ["P9:c9"]}]}
    warnings = bo.guard_citations(out, {"P1:c0"})
    assert [f["label"] for f in out["market_figures"]] == ["ok"]
    assert any("made up" in w for w in warnings)
