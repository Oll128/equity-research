import json
import os
import sys
from datetime import date, datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _ai_capital_rag as rag
import _ai_capital_store as store
import ingest_paper as ingest
from _rag_fakes import FakeEmbedder, fake_parser

NOW = datetime(2026, 10, 14, 9, 0, tzinfo=timezone.utc)


def test_store_paper_writes_original_and_queued_meta(tmp_path):
    meta, created = ingest.store_paper(b"%PDF-1.4 fake", "liquid_cooling.pdf", root=tmp_path, now=NOW)
    assert created and meta["status"] == "queued"
    assert meta["paper_id"].startswith("2026-10-14_") and ingest.is_valid_paper_id(meta["paper_id"])
    assert meta["title"] == "liquid cooling" and meta["title_from_filename"]
    assert (tmp_path / "papers" / meta["paper_id"] / "original.pdf").read_bytes() == b"%PDF-1.4 fake"
    assert ingest.load_index(tmp_path)["papers"][0]["status"] == "queued"


def test_store_paper_dedupes_on_bytes(tmp_path):
    m1, c1 = ingest.store_paper(b"same", "a.pdf", root=tmp_path)
    m2, c2 = ingest.store_paper(b"same", "renamed.pdf", root=tmp_path)
    assert c1 and not c2 and m1["paper_id"] == m2["paper_id"]
    assert len(ingest.load_index(tmp_path)["papers"]) == 1


@pytest.mark.parametrize("name,data,msg", [
    ("notes.txt", b"x", "Unsupported"), ("a.pdf", b"", "empty"), ("noext", b"x", "Unsupported")])
def test_store_paper_rejects_bad_input(tmp_path, name, data, msg):
    with pytest.raises(ValueError, match=msg):
        ingest.store_paper(data, name, root=tmp_path)


def test_store_paper_rejects_oversized(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "MAX_BYTES", 10)
    with pytest.raises(ValueError, match="limit"):
        ingest.store_paper(b"x" * 11, "a.pdf", root=tmp_path)


def test_filename_path_components_are_stripped(tmp_path):
    meta, _ = ingest.store_paper(b"x", "../../etc/evil.pdf", root=tmp_path)
    assert meta["filename"] == "evil.pdf"


def test_process_paper_indexes_chunks_and_takes_parsed_title(tmp_path):
    meta, _ = ingest.store_paper(b"pdf", "upload.pdf", root=tmp_path)
    parser = fake_parser(["cold plates dominate", "cdu share rising"])
    out = ingest.process_paper(meta["paper_id"], tmp_path, parser=parser, embedder=FakeEmbedder())
    assert out["status"] == "indexed" and out["chunks"] == 2 and out["pages"] == 12 and out["tables"] == 2
    assert out["title"] == "Liquid Cooling Outlook 2026"
    pdir = tmp_path / "papers" / meta["paper_id"]
    assert (pdir / "paper.md").read_text().startswith("# Liquid Cooling")
    assert json.loads((pdir / "paper.json").read_text()) == {"name": "Liquid Cooling Outlook 2026"}
    chunks, _, _ = rag.load(tmp_path)
    assert [c["pages"] for c in chunks] == [[1], [2]]
    assert all(c["source_kind"] == "paper" and c["title"] == "Liquid Cooling Outlook 2026" for c in chunks)
    assert chunks[0]["embed_text"].startswith("Market outlook")


def test_explicit_title_is_kept(tmp_path):
    meta, _ = ingest.store_paper(b"pdf", "upload.pdf", title="My title", root=tmp_path)
    out = ingest.process_paper(meta["paper_id"], tmp_path, parser=fake_parser(["x"]), embedder=FakeEmbedder())
    assert out["title"] == "My title"


def test_parse_failure_keeps_original_and_records_error(tmp_path):
    meta, _ = ingest.store_paper(b"pdf", "broken.pdf", root=tmp_path)

    def boom(path, ocr=False):
        raise RuntimeError("encrypted PDF")
    out = ingest.process_paper(meta["paper_id"], tmp_path, parser=boom, embedder=FakeEmbedder())
    assert out["status"] == "failed" and "encrypted PDF" in out["error"]
    assert (tmp_path / "papers" / meta["paper_id"] / "original.pdf").exists()
    assert ingest.load_index(tmp_path)["papers"][0]["status"] == "failed"


def test_no_text_suggests_ocr(tmp_path):
    meta, _ = ingest.store_paper(b"pdf", "scan.pdf", root=tmp_path)
    out = ingest.process_paper(meta["paper_id"], tmp_path, parser=fake_parser([]), embedder=FakeEmbedder())
    assert out["status"] == "failed" and "--ocr" in out["error"]


def test_ocr_flag_passed_to_parser(tmp_path):
    meta, _ = ingest.store_paper(b"pdf", "scan.pdf", root=tmp_path)
    parser = fake_parser(["x"])
    ingest.process_paper(meta["paper_id"], tmp_path, parser=parser, embedder=FakeEmbedder(), ocr=True)
    assert parser.calls[0][1] is True


def test_ingest_file_skips_already_indexed(tmp_path):
    f = tmp_path / "p.pdf"
    f.write_bytes(b"pdf")
    parser = fake_parser(["x"])
    root = tmp_path / "data"
    ingest.ingest_file(f, root=root, parser=parser, embedder=FakeEmbedder())
    ingest.ingest_file(f, root=root, parser=parser, embedder=FakeEmbedder())
    assert len(parser.calls) == 1


def test_list_papers_includes_headings(tmp_path):
    meta, _ = ingest.store_paper(b"pdf", "a.pdf", root=tmp_path)
    ingest.process_paper(meta["paper_id"], tmp_path, parser=fake_parser(["x"]), embedder=FakeEmbedder())
    assert ingest.list_papers(tmp_path)[0]["headings"] == ["Introduction", "Market outlook"]


def test_unknown_paper_raises(tmp_path):
    with pytest.raises(KeyError):
        ingest.process_paper("2026-10-14_deadbeef", tmp_path, parser=fake_parser(["x"]), embedder=FakeEmbedder())
    assert ingest.read_meta("../../x", tmp_path) is None


def test_split_paragraphs_packs_and_hard_splits():
    parts = ingest.split_paragraphs("a\n\nb\n\n" + "x" * 25, max_chars=10)
    assert parts == ["a\n\nb", "x" * 10, "x" * 10, "x" * 5]


def test_index_library_docs(tmp_path):
    store.store_document("Vertiv CDU note\n\nSecond paragraph.", title="Note", root=tmp_path)
    assert ingest.index_library_docs(tmp_path, embedder=FakeEmbedder()) == 1
    chunks, _, _ = rag.load(tmp_path)
    assert chunks[0]["source_kind"] == "doc" and chunks[0]["title"] == "Note"


def test_index_news_replaces_previous_headlines(tmp_path):
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    stock = {"stocks": {"VRT": {"news": [{"title": "Vertiv wins order", "publisher": "Reuters",
                                          "published": "2026-10-13", "link": "https://reuters.com/a"}]},
                        "AAON": {"news": []}}}
    (tmp / "ai_capital_stock_data_2026-10-13.json").write_text(json.dumps(stock))
    (tmp / "ai_capital_stock_data_2026-10-01.json").write_text(json.dumps({"stocks": {}}))
    assert ingest.latest_stock_date(tmp) == date(2026, 10, 13)
    e = FakeEmbedder()
    assert ingest.index_news(None, tmp_path, tmp_dir=tmp, embedder=e) == 1
    assert ingest.index_news(None, tmp_path, tmp_dir=tmp, embedder=e) == 1
    chunks, _, _ = rag.load(tmp_path)
    assert len(chunks) == 1
    c = chunks[0]
    assert c["source_kind"] == "news" and c["publisher_tier"] == 1 and c["url"] == "https://reuters.com/a"
    assert "Vertiv wins order" in c["text"]


def test_index_news_without_file_clears_news(tmp_path):
    rag.replace_source("news:VRT", [{"source_kind": "news", "title": "t", "text": "old"}], FakeEmbedder(), tmp_path)
    assert ingest.index_news(None, tmp_path, tmp_dir=tmp_path / "none", embedder=FakeEmbedder()) == 0
    assert rag.load(tmp_path)[0] == []


@pytest.mark.skipif(not __import__("importlib").util.find_spec("docling"), reason="docling not installed")
def test_real_docling_smoke(tmp_path):
    """Converts a tiny generated PDF with real docling (downloads models on first run)."""
    from fpdf import FPDF
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.multi_cell(0, 8, "Liquid Cooling Outlook\n\nRack densities for AI clusters now exceed 100 kW per rack, "
                         "pushing operators to direct-to-chip cold plates and coolant distribution units.")
    path = tmp_path / "smoke.pdf"
    pdf.output(str(path))
    parsed = ingest.parse_with_docling(path)
    assert parsed["pages"] == 1 and parsed["chunks"]
    assert "100 kW" in " ".join(c["text"] for c in parsed["chunks"])
    assert parsed["chunks"][0]["pages"] == [1]


def test_index_news_prefers_cooling_news_file(tmp_path):
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    stock = {"stocks": {"VRT": {"news": [{"title": "Old Yahoo item", "publisher": "Yahoo"}]}, "MU": {"news": [
        {"title": "Micron item", "publisher": "Barrons.com"}]}}}
    (tmp / "ai_capital_stock_data_2026-12-09.json").write_text(json.dumps(stock))
    cooling = {"tickers": {"VRT": [{"title": "Vertiv CDU order", "publisher": "Reuters", "published": "2026-12-08",
                                    "link": "https://reuters.com/v"}],
                           "AAON": [{"title": "AAON BasX backlog", "publisher": "Biztoc.com"}]}}
    (tmp / "ai_capital_cooling_news_2026-12-09.json").write_text(json.dumps(cooling))
    assert ingest.index_news(None, tmp_path, tmp_dir=tmp, embedder=FakeEmbedder()) == 3
    texts = " ".join(c["text"] for c in rag.load(tmp_path)[0])
    assert "Vertiv CDU order" in texts and "AAON BasX backlog" in texts and "Old Yahoo item" not in texts
