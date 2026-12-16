"""
Ingest research papers (PDF / DOCX) into the AI Physical Capital RAG store.

Free — no Claude call. docling parses the layout (sections, tables, page
provenance), HybridChunker splits it into heading-aware chunks sized for the
embedding model, and the chunks are embedded locally.

    data/ai_capital/papers/
      index.json                    one row per paper
      <paper_id>/original.<ext>     the uploaded file, never modified
      <paper_id>/paper.md           docling markdown export
      <paper_id>/paper.json         DoclingDocument (lossless)
      <paper_id>/meta.json          title, filename, sha256, status, pages, tables, chunks, error

The original file is written before parsing, so a docling failure never loses
a paper (status "failed", re-run with --reindex-all or --file).

Usage:
    python tools/ingest_paper.py --file paper.pdf [--title "..."] [--ocr]
    python tools/ingest_paper.py --reindex-all          # re-parse + re-embed every paper
    python tools/ingest_paper.py --library              # index pasted Library docs
    python tools/ingest_paper.py --news [--date YYYY-MM-DD]   # index fetched ticker headlines

First run downloads the docling layout models and the embedding model
(one-time, free).
"""

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _ai_capital_rag as rag  # noqa: E402
import _ai_capital_store as store  # noqa: E402
import _institutional as inst  # noqa: E402
from _publishers import publisher_tier  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TMP_DIR = PROJECT_ROOT / ".tmp"
ALLOWED_EXTS = (".pdf", ".docx")
MAX_BYTES = 50 * 1024 * 1024
MAX_CHUNK_TOKENS = 512
DOC_CHUNK_CHARS = 1500
STATUSES = ("queued", "parsing", "indexed", "failed")

_PAPER_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_[0-9a-f]{8}$")


def papers_dir(root=store.DATA_ROOT):
    return Path(root) / "papers"


def is_valid_paper_id(paper_id):
    return isinstance(paper_id, str) and bool(_PAPER_ID_RE.match(paper_id))


def load_index(root=store.DATA_ROOT):
    path = papers_dir(root) / "index.json"
    if not path.exists():
        return {"papers": []}
    return json.loads(path.read_text(encoding="utf-8"))


def read_meta(paper_id, root=store.DATA_ROOT):
    path = papers_dir(root) / paper_id / "meta.json"
    if not is_valid_paper_id(paper_id) or not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _write_meta_unlocked(meta, root):
    store._write_json(papers_dir(root) / meta["paper_id"] / "meta.json", meta)
    index = load_index(root)
    row = {k: meta.get(k) for k in ("paper_id", "title", "filename", "uploaded_at", "sha256",
                                     "status", "pages", "tables", "chunks", "error", "bank")}
    index["papers"] = [r for r in index["papers"] if r["paper_id"] != meta["paper_id"]] + [row]
    store._write_json(papers_dir(root) / "index.json", index)


def _write_meta(meta, root):
    """Write meta.json and mirror its summary fields into index.json."""
    with store._INDEX_LOCK:
        _write_meta_unlocked(meta, root)


def list_papers(root=store.DATA_ROOT):
    """Index rows newest first, each with its section headings (for the dashboard)."""
    rows = sorted(load_index(root)["papers"], key=lambda r: r["uploaded_at"], reverse=True)
    out = []
    for r in rows:
        meta = read_meta(r["paper_id"], root) or {}
        out.append(dict(r, headings=meta.get("headings", [])))
    return out


# ---------- store the upload ----------

def _check_bank(bank):
    """Normalise an optional bank tag (Institutional Analysis). Raises ValueError if unknown."""
    bank = (bank or "").strip().upper() or None
    if bank and bank not in inst.bank_ids():
        raise ValueError(f"Unknown bank {bank!r}; use one of {', '.join(inst.bank_ids())}.")
    return bank


def set_paper_bank(paper_id, bank, root=store.DATA_ROOT):
    """Tag (or untag, bank=None) a stored paper as a bank's research. Returns the meta."""
    bank = _check_bank(bank)
    with store._INDEX_LOCK:
        meta = read_meta(paper_id, root)
        if meta is None:
            raise KeyError(paper_id)
        meta["bank"] = bank
        _write_meta_unlocked(meta, root)
    return meta


def store_paper(data, filename, title=None, root=store.DATA_ROOT, now=None, bank=None):
    """Persist the uploaded bytes. Returns (meta, created).

    Dedupes on sha256 of the bytes: a repeat returns the existing meta with
    created=False (a bank tag given on the repeat is applied). Raises ValueError
    for empty, oversized or wrong-type files, or an unknown bank.
    """
    bank = _check_bank(bank)
    filename = Path(filename or "").name
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise ValueError(f"Unsupported file type {ext or '(none)'!r}; upload a PDF or DOCX.")
    if not data:
        raise ValueError("File is empty.")
    if len(data) > MAX_BYTES:
        raise ValueError(f"File is {len(data) / 1e6:.1f} MB; the limit is {MAX_BYTES // (1024 * 1024)} MB.")
    root = Path(root)
    sha = hashlib.sha256(data).hexdigest()
    with store._INDEX_LOCK:
        for row in load_index(root)["papers"]:
            if row["sha256"] == sha:
                meta = read_meta(row["paper_id"], root)
                if bank and meta.get("bank") != bank:
                    meta["bank"] = bank
                    _write_meta_unlocked(meta, root)
                return meta, False
        now = now or datetime.now(timezone.utc)
        paper_id = f"{now:%Y-%m-%d}_{sha[:8]}"
        pdir = papers_dir(root) / paper_id
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / f"original{ext}").write_bytes(data)
        meta = {
            "paper_id": paper_id,
            "title": (title or "").strip() or Path(filename).stem.replace("_", " "),
            "title_from_filename": not (title or "").strip(),  # replaced by the parsed title
            "filename": filename,
            "ext": ext,
            "uploaded_at": now.isoformat(timespec="seconds"),
            "sha256": sha,
            "status": "queued",
            "pages": None, "tables": None, "chunks": None, "headings": [],
            "error": None,
            "bank": bank,
        }
        _write_meta_unlocked(meta, root)
    return meta, True


# ---------- docling ----------

_CONVERTERS = {}
_CHUNKER = None


def _converter(ocr):
    if ocr not in _CONVERTERS:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption
        opts = PdfPipelineOptions()
        opts.do_ocr = ocr
        opts.do_table_structure = True
        _CONVERTERS[ocr] = DocumentConverter(
            format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
    return _CONVERTERS[ocr]


def _chunker():
    global _CHUNKER
    if _CHUNKER is None:
        from docling.chunking import HybridChunker
        from docling_core.transforms.chunker.tokenizer.huggingface import HuggingFaceTokenizer
        from transformers import AutoTokenizer
        tok = HuggingFaceTokenizer(tokenizer=AutoTokenizer.from_pretrained(rag.EMBED_MODEL),
                                   max_tokens=MAX_CHUNK_TOKENS)
        _CHUNKER = HybridChunker(tokenizer=tok, merge_peers=True)
    return _CHUNKER


def _doc_title(doc):
    from docling_core.types.doc import DocItemLabel
    for item, _level in doc.iterate_items():
        if getattr(item, "label", None) == DocItemLabel.TITLE and item.text.strip():
            return item.text.strip()
    return None


def _doc_headings(doc, limit=40):
    from docling_core.types.doc import DocItemLabel
    out = []
    for item, _level in doc.iterate_items():
        if getattr(item, "label", None) == DocItemLabel.SECTION_HEADER and item.text.strip():
            out.append(item.text.strip())
            if len(out) >= limit:
                break
    return out


def parse_with_docling(path, ocr=False):
    """Parse one file. Returns a dict the rest of the pipeline consumes:
    {markdown, document (dict), title, pages, tables, headings,
     chunks: [{text, embed_text, heading_path, pages}]}
    """
    result = _converter(ocr).convert(str(path))
    doc = result.document
    chunker = _chunker()
    chunks = []
    for ch in chunker.chunk(dl_doc=doc):
        pages = sorted({prov.page_no for item in ch.meta.doc_items for prov in (item.prov or [])})
        chunks.append({
            "text": ch.text,
            "embed_text": chunker.contextualize(chunk=ch),
            "heading_path": list(ch.meta.headings or []),
            "pages": pages,
        })
    return {
        "markdown": doc.export_to_markdown(),
        "document": doc.export_to_dict(),
        "title": _doc_title(doc),
        "pages": doc.num_pages(),
        "tables": len(doc.tables),
        "headings": _doc_headings(doc),
        "chunks": chunks,
    }


# ---------- process ----------

def process_paper(paper_id, root=store.DATA_ROOT, parser=None, embedder=None, ocr=False):
    """Parse → chunk → embed → index one stored paper. Never raises; returns the meta."""
    root = Path(root)
    meta = read_meta(paper_id, root)
    if meta is None:
        raise KeyError(paper_id)
    meta.update(status="parsing", error=None)
    _write_meta(meta, root)
    pdir = papers_dir(root) / paper_id
    try:
        parsed = (parser or parse_with_docling)(pdir / f"original{meta['ext']}", ocr=ocr)
        if not parsed["chunks"]:
            raise ValueError("No text found — if this is a scanned PDF, re-run with --ocr.")
        store._atomic_write(pdir / "paper.md", parsed["markdown"])
        store._write_json(pdir / "paper.json", parsed["document"])
        if meta.get("title_from_filename") and parsed.get("title"):
            meta["title"] = parsed["title"][:200]
            meta["title_from_filename"] = False
        rag.replace_source(paper_id, [
            dict(c, source_kind="paper", title=meta["title"]) for c in parsed["chunks"]
        ], embedder or rag.default_embedder(), root)
        meta.update(status="indexed", pages=parsed["pages"], tables=parsed["tables"],
                    chunks=len(parsed["chunks"]), headings=parsed["headings"],
                    indexed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    except Exception as exc:  # parse errors, encrypted PDFs, model download failures
        meta.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    _write_meta(meta, root)
    return meta


def ingest_file(path, title=None, root=store.DATA_ROOT, parser=None, embedder=None, ocr=False, bank=None):
    path = Path(path)
    meta, created = store_paper(path.read_bytes(), path.name, title=title, root=root, bank=bank)
    if not created and meta["status"] == "indexed":
        return meta
    return process_paper(meta["paper_id"], root, parser=parser, embedder=embedder, ocr=ocr)


def reindex_all(root=store.DATA_ROOT, parser=None, embedder=None, ocr=False):
    return [process_paper(r["paper_id"], root, parser=parser, embedder=embedder, ocr=ocr)
            for r in load_index(root)["papers"]]


# ---------- other sources: pasted docs + ticker news ----------

def split_paragraphs(text, max_chars=DOC_CHUNK_CHARS):
    """Greedy paragraph packing; a single over-long paragraph is hard-split."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        while len(p) > max_chars:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(p[:max_chars])
            p = p[max_chars:]
        if cur and len(cur) + len(p) + 2 > max_chars:
            chunks.append(cur)
            cur = p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        chunks.append(cur)
    return chunks


def index_library_docs(root=store.DATA_ROOT, embedder=None):
    """(Re)index every pasted Library document as source_kind "doc". Returns chunk count."""
    embedder = embedder or rag.default_embedder()
    total = 0
    for row in store.list_library(root):
        meta = store.read_meta(row["doc_id"], root)
        parts = split_paragraphs(store.read_document(row["doc_id"], root))
        rag.replace_source(row["doc_id"], [
            {"source_kind": "doc", "title": meta["title"], "text": t,
             "embed_text": f"{meta['title']}\n{t}", "url": meta.get("source_url")}
            for t in parts], embedder, root)
        total += len(parts)
    return total


def latest_stock_date(tmp_dir=TMP_DIR):
    """Date of the newest .tmp/ai_capital_stock_data_<date>.json, or None."""
    dates = []
    for f in Path(tmp_dir).glob("ai_capital_stock_data_*.json"):
        try:
            dates.append(datetime.strptime(f.stem.rsplit("_", 1)[-1], "%Y-%m-%d").date())
        except ValueError:
            continue
    return max(dates) if dates else None


def index_news(run_date=None, root=store.DATA_ROOT, tmp_dir=TMP_DIR, embedder=None):
    """Replace all news chunks with the headlines in .tmp/ai_capital_stock_data_<date>.json
    (default: the newest such file).

    Returns the number of headlines indexed (0 if there is no file).
    """
    run_date = run_date or latest_stock_date(tmp_dir)
    rag.remove_kind("news", root)
    if run_date is None:
        return 0
    path = Path(tmp_dir) / f"ai_capital_stock_data_{run_date.isoformat()}.json"
    if not path.exists():
        return 0
    stocks = json.loads(path.read_text(encoding="utf-8")).get("stocks", {})
    # Yahoo has little or no news for the cooling names; tools/fetch_cooling_news.py fills that gap.
    # Where its file exists for the same date, its headlines replace Yahoo's for those tickers.
    cooling = Path(tmp_dir) / f"ai_capital_cooling_news_{run_date.isoformat()}.json"
    if cooling.exists():
        for ticker, items in (json.loads(cooling.read_text(encoding="utf-8")).get("tickers") or {}).items():
            stocks[ticker] = dict(stocks.get(ticker) or {}, news=items)
    embedder = embedder or rag.default_embedder()
    total = 0
    for ticker, s in sorted(stocks.items()):
        items = [n for n in (s.get("news") or []) if n.get("title")]
        if not items:
            continue
        rag.replace_source(f"news:{ticker}", [
            {"chunk_id": f"news:{ticker}:{i}", "source_kind": "news",
             "title": f"{ticker} — {n.get('publisher') or 'unknown'}",
             "text": f"{n['title']} ({n.get('publisher') or 'unknown publisher'}, {n.get('published') or 'undated'})",
             "pages": [], "heading_path": [ticker, str(n.get("published") or "")],
             "url": n.get("link"), "publisher_tier": publisher_tier(n.get("publisher"))}
            for i, n in enumerate(items)], embedder, root)
        total += len(items)
    return total


def main(argv=None):
    p = argparse.ArgumentParser(description="Ingest research papers into the AI Physical Capital RAG store.")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--file", help="PDF or DOCX to ingest")
    g.add_argument("--reindex-all", action="store_true", help="Re-parse and re-embed every stored paper")
    g.add_argument("--library", action="store_true", help="Index pasted Library documents")
    g.add_argument("--news", action="store_true", help="Index ticker headlines from .tmp stock data")
    p.add_argument("--title")
    p.add_argument("--bank", help="Tag the paper as bank research: JPM, GS, MS, C or BAC")
    p.add_argument("--ocr", action="store_true", help="OCR scanned PDFs (slower)")
    p.add_argument("--date", help="Date of the .tmp stock data for --news (default: newest file)")
    args = p.parse_args(argv)

    root = store.DATA_ROOT
    if args.library:
        print(f"Indexed {index_library_docs(root)} chunks from the Library.")
        return 0
    if args.news:
        d = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else None
        print(f"Indexed {index_news(d, root)} headlines.")
        return 0
    try:
        metas = ([ingest_file(args.file, title=args.title, root=root, ocr=args.ocr, bank=args.bank)] if args.file
                 else reindex_all(root, ocr=args.ocr))
    except (ValueError, FileNotFoundError) as exc:
        print(f"Error: {exc}")
        return 2
    for m in metas:
        line = f"{m['paper_id']}  {m['status']}  {m['title']}"
        if m["status"] == "indexed":
            line += f"  ({m['pages']} pages, {m['tables']} tables, {m['chunks']} chunks)"
        if m.get("error"):
            line += f"  — {m['error']}"
        print(line)
    return 0 if all(m["status"] == "indexed" for m in metas) else 1


if __name__ == "__main__":
    sys.exit(main())
