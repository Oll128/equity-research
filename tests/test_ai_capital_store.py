import json
import os
import sys
import threading
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _ai_capital_store as store

DAY1 = datetime(2026, 10, 1, 9, 0, tzinfo=timezone.utc)
DAY2 = datetime(2026, 10, 2, 9, 0, tzinfo=timezone.utc)


def test_store_writes_raw_meta_and_index(tmp_path):
    meta, created = store.store_document("Vertiv CDU note", title="Note", source_type="article",
                                         source_url="https://x.com/a", root=tmp_path, now=DAY1)
    assert created
    assert meta["doc_id"].startswith("2026-10-01_") and len(meta["doc_id"]) == 19
    assert (tmp_path / "documents" / f"{meta['doc_id']}.txt").read_text() == "Vertiv CDU note"
    on_disk = json.loads((tmp_path / "documents" / f"{meta['doc_id']}.meta.json").read_text())
    assert on_disk == meta
    assert set(meta) == {"doc_id", "title", "source_type", "source_url", "pasted_at", "sha256", "char_count"}
    row = store.load_index(tmp_path)["documents"][0]
    assert row["doc_id"] == meta["doc_id"] and row["status"] == "pending" and row["template_version"] is None


def test_raw_text_is_stored_byte_for_byte(tmp_path):
    text = "  line one\n\nline two  \n"
    meta, _ = store.store_document(text, root=tmp_path, now=DAY1)
    assert store.read_document(meta["doc_id"], tmp_path) == text


def test_dedupe_ignores_surrounding_whitespace_and_date(tmp_path):
    first, created1 = store.store_document("Same text", title="A", root=tmp_path, now=DAY1)
    second, created2 = store.store_document("  Same text\n", title="B", root=tmp_path, now=DAY2)
    assert created1 and not created2
    assert second["doc_id"] == first["doc_id"] and second["title"] == "A"
    assert len(store.load_index(tmp_path)["documents"]) == 1
    assert len(list((tmp_path / "documents").glob("*.txt"))) == 1


@pytest.mark.parametrize("text", ["", "   \n\t", None])
def test_empty_text_rejected(tmp_path, text):
    with pytest.raises(ValueError):
        store.store_document(text, root=tmp_path)
    assert not (tmp_path / "index.json").exists()


def test_oversized_text_rejected(tmp_path):
    with pytest.raises(ValueError):
        store.store_document("x" * (store.MAX_CHARS + 1), root=tmp_path)


def test_unknown_source_type_becomes_other_and_title_defaults(tmp_path):
    meta, _ = store.store_document("First line here\nmore", source_type="podcast", root=tmp_path)
    assert meta["source_type"] == "other"
    assert meta["title"] == "First line here"
    assert meta["source_url"] is None


def test_write_envelope_updates_index(tmp_path):
    meta, _ = store.store_document("abc", root=tmp_path)
    env = {"doc_id": meta["doc_id"], "status": "ok", "error": None, "model": "m",
           "template_version": "v1", "synthesised_at": "t", "synthesis": {"summary": "s"}}
    store.write_envelope(env, tmp_path)
    assert store.read_envelope(meta["doc_id"], tmp_path) == env
    row = store.load_index(tmp_path)["documents"][0]
    assert row["status"] == "ok" and row["template_version"] == "v1"


def test_read_envelope_missing_returns_none(tmp_path):
    meta, _ = store.store_document("abc", root=tmp_path)
    assert store.read_envelope(meta["doc_id"], tmp_path) is None


def test_no_temp_files_left_behind(tmp_path):
    store.store_document("abc", root=tmp_path)
    assert not list(tmp_path.rglob("*.tmp"))


@pytest.mark.parametrize("doc_id,ok", [
    ("2026-10-01_0a1b2c3d", True),
    ("../../etc/passwd", False),
    ("2026-10-01_0A1B2C3D", False),
    ("2026-10-01_0a1b2c3", False),
    ("", False),
    (None, False),
])
def test_is_valid_doc_id(doc_id, ok):
    assert store.is_valid_doc_id(doc_id) is ok


def test_document_exists(tmp_path):
    meta, _ = store.store_document("abc", root=tmp_path)
    assert store.document_exists(meta["doc_id"], tmp_path)
    assert not store.document_exists("2026-01-01_00000000", tmp_path)
    assert not store.document_exists("../index", tmp_path)


def test_concurrent_stores_keep_every_row(tmp_path):
    threads = [threading.Thread(target=store.store_document, args=(f"doc {i}",), kwargs={"root": tmp_path})
               for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(store.load_index(tmp_path)["documents"]) == 20


def test_list_library_newest_first_with_envelope(tmp_path):
    old, _ = store.store_document("old", root=tmp_path, now=DAY1)
    new, _ = store.store_document("new", root=tmp_path, now=DAY2)
    lib = store.list_library(tmp_path)
    assert [r["doc_id"] for r in lib] == [new["doc_id"], old["doc_id"]]
    assert lib[0]["envelope"] is None


def test_server_token_created_once_and_stable(tmp_path):
    first = store.get_or_create_token(tmp_path)
    assert len(first) >= 32
    assert store.get_or_create_token(tmp_path) == first
