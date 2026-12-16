import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _institutional as inst
import build_institutional_view as biv
import ingest_paper as ingest
from _rag_fakes import FakeClient

COOL = "Liquid cooling demand in AI data centers keeps rising; Vertiv CDU orders up."


def _seed_items(root):
    index = inst.load_index(root)
    for url, banks, prov, pub in [
        ("https://www.goldmansachs.com/insights/cooling", ["GS"], "bank-published", "2026-10-01"),
        ("https://news.example.com/ms-vertiv", ["MS", "GS"], "press", "2026-10-05"),
    ]:
        inst.upsert_item({"item_id": inst.item_id(url), "url": url, "title": f"{banks[0]} on cooling",
                          "banks": banks, "provenance": prov, "published": pub, "discovered_at": "x",
                          "via": "search", "text": "Intro about rates.\n\n" + COOL}, index, root)
    inst.save_index(index, root)


def _seed_pdf(root):
    meta, _ = ingest.store_paper(b"%PDF fake", "jpm_note.pdf", title="JPM thermal note", root=root, bank="jpm")
    meta.update(status="indexed")
    ingest._write_meta(meta, root)
    pid = meta["paper_id"]
    return [{"source_id": pid, "chunk_id": f"{pid}:c0", "text": "Disclaimer boilerplate.", "pages": [9]},
            {"source_id": pid, "chunk_id": f"{pid}:c3", "text": COOL, "pages": [2], "heading_path": ["Thermal"]}]


def _view(refs):
    banks = [{"bank": b, "coverage": "none", "headline": "Nothing.", "claims": [], "tickers": []}
             for b in ("JPM", "MS", "C", "BAC")]
    banks.append({"bank": "GS", "coverage": "thin", "headline": "Bullish on liquid cooling.",
                  "claims": [{"text": "Cooling demand up.", "chain": "cooling", "refs": refs}],
                  "tickers": [{"ticker": "VRT", "chain": "cooling", "view": "Buy", "refs": refs}]})
    return json.dumps({"summary": [{"text": "Banks see cooling demand up.", "chain": "cooling", "refs": refs}],
                       "banks": banks,
                       "consensus": [], "divergence": [{"topic": "Timing", "chain": "cooling", "positions": [
                           {"bank": "GS", "text": "Now.", "refs": refs}]}], "gaps": ["No Citi evidence."]})


def test_template_placeholders():
    prompt, schema, version = biv.load_template()
    for ph in ("{{AS_OF}}", "{{LAYERS}}", "{{TICKERS}}", "{{SC_LAYERS}}", "{{SC_TICKERS}}", "{{SOURCES}}",
               "{{SCHEMA}}", "{{EVIDENCE}}"):
        assert ph in prompt
    assert prompt.index("{{EVIDENCE}}") > prompt.index("{{SCHEMA}}") and len(version) == 12


def test_bank_tag_on_paper_validated_and_indexed(tmp_path):
    with pytest.raises(ValueError):
        ingest.store_paper(b"x", "a.pdf", root=tmp_path, bank="UBS")
    meta, _ = ingest.store_paper(b"x", "a.pdf", root=tmp_path, bank="gs")
    assert meta["bank"] == "GS" and ingest.load_index(tmp_path)["papers"][0]["bank"] == "GS"
    assert ingest.set_paper_bank(meta["paper_id"], None, tmp_path)["bank"] is None
    again, created = ingest.store_paper(b"x", "a.pdf", root=tmp_path, bank="MS")
    assert not created and again["bank"] == "MS"


def test_evidence_groups_by_bank_pdf_first_with_refs(tmp_path):
    _seed_items(tmp_path)
    chunks = _seed_pdf(tmp_path)
    ev, used = biv.gather_evidence(tmp_path, chunks=chunks)
    refs = [e["ref"] for e in ev]
    pid = chunks[0]["source_id"]
    assert refs[0] == "JPM-PDF1:c3" and "JPM-PDF1:c0" not in refs  # boilerplate chunk dropped
    assert "GS-1" in refs and "MS-1" in refs
    ms = next(e for e in ev if e["ref"] == "MS-1")
    assert ms["banks"] == ["MS", "GS"] and "Vertiv" in ms["text"]
    assert {u["provenance"] for u in used} == {"user-pdf", "bank-published", "press"}
    prep = biv.prepare(tmp_path, chunks=chunks)
    assert "=== J.P. Morgan (JPM) ===" in prep["prompt"] and "(also names GS)" in prep["prompt"]


def test_build_ok_guards_refs_and_writes_latest(tmp_path):
    _seed_items(tmp_path)
    client = FakeClient([_view(["GS-1", "GS-99"])])
    env = biv.build(tmp_path, client=client, chunks=[])
    assert env["status"] == "ok" and any("GS-99" in w for w in env["warnings"])
    gs = next(b for b in env["view"]["banks"] if b["bank"] == "GS")
    assert gs["claims"][0]["refs"] == ["GS-1"]
    assert env["evidence"]["GS-1"]["url"] == "https://www.goldmansachs.com/insights/cooling"
    assert biv.load_latest(tmp_path)["status"] == "ok"


def test_no_evidence_is_pending_without_call(tmp_path):
    client = FakeClient([])
    env = biv.build(tmp_path, client=client, chunks=[])
    assert env["status"] == "pending" and "No bank research" in env["error"] and client.calls == []
    assert biv.load_latest(tmp_path) is None


def test_failed_build_keeps_previous_latest(tmp_path):
    _seed_items(tmp_path)
    biv.build(tmp_path, client=FakeClient([_view(["GS-1"])]), chunks=[])
    env = biv.build(tmp_path, client=FakeClient(["not json", "still not json"]), chunks=[])
    assert env["status"] == "failed" and biv.load_latest(tmp_path)["status"] == "ok"
