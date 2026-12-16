"""
Storage for pasted AI Physical Capital documents and their syntheses.

Everything lives under data/ai_capital/ (gitignored — private/copyrighted
material). Raw text is written before any Claude call, so a synthesis failure
never loses a document. Raw text files are never modified.

    data/ai_capital/
      documents/<doc_id>.txt        raw pasted text
      documents/<doc_id>.meta.json  doc_id, title, source_type, source_url, pasted_at, sha256, char_count
      syntheses/<doc_id>.json       envelope + schema-defined body
      index.json                    one row per document
"""

import hashlib
import json
import os
import re
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_ROOT = PROJECT_ROOT / "data" / "ai_capital"
MAX_CHARS = 400_000
SOURCE_TYPES = ("tweet", "article", "broker_note", "transcript", "other")

_DOC_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_[0-9a-f]{8}$")
# The Flask server is threaded; every read-modify-write of index.json holds this.
_INDEX_LOCK = threading.Lock()


def is_valid_doc_id(doc_id):
    return isinstance(doc_id, str) and bool(_DOC_ID_RE.match(doc_id))


def _atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _write_json(path, obj):
    _atomic_write(path, json.dumps(obj, indent=2, ensure_ascii=False))


def _fingerprint(text):
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def _default_title(text):
    return text.strip().splitlines()[0].strip()[:80]


def load_index(root=DATA_ROOT):
    path = Path(root) / "index.json"
    if not path.exists():
        return {"documents": []}
    return json.loads(path.read_text(encoding="utf-8"))


def read_meta(doc_id, root=DATA_ROOT):
    return json.loads((Path(root) / "documents" / f"{doc_id}.meta.json").read_text(encoding="utf-8"))


def read_document(doc_id, root=DATA_ROOT):
    return (Path(root) / "documents" / f"{doc_id}.txt").read_text(encoding="utf-8")


def document_exists(doc_id, root=DATA_ROOT):
    return is_valid_doc_id(doc_id) and (Path(root) / "documents" / f"{doc_id}.txt").exists()


def store_document(text, title=None, source_type="other", source_url=None,
                   root=DATA_ROOT, now=None):
    """Persist raw text + metadata. Returns (meta, created).

    Dedupes on the sha256 of the stripped text, regardless of date: a repeat
    returns the existing meta with created=False and writes nothing.
    Raises ValueError for empty or oversized text.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Text is empty.")
    if len(text) > MAX_CHARS:
        raise ValueError(f"Text is {len(text):,} characters; the limit is {MAX_CHARS:,}.")
    root = Path(root)
    sha = _fingerprint(text)
    with _INDEX_LOCK:
        index = load_index(root)
        for row in index["documents"]:
            if row["sha256"] == sha:
                return read_meta(row["doc_id"], root), False
        now = now or datetime.now(timezone.utc)
        doc_id = f"{now:%Y-%m-%d}_{sha[:8]}"
        meta = {
            "doc_id": doc_id,
            "title": (title or "").strip() or _default_title(text),
            "source_type": source_type if source_type in SOURCE_TYPES else "other",
            "source_url": (source_url or "").strip() or None,
            "pasted_at": now.isoformat(timespec="seconds"),
            "sha256": sha,
            "char_count": len(text),
        }
        _atomic_write(root / "documents" / f"{doc_id}.txt", text)
        _write_json(root / "documents" / f"{doc_id}.meta.json", meta)
        index["documents"].append({
            "doc_id": doc_id,
            "title": meta["title"],
            "source_type": meta["source_type"],
            "pasted_at": meta["pasted_at"],
            "sha256": sha,
            "status": "pending",
            "template_version": None,
        })
        _write_json(root / "index.json", index)
    return meta, True


def read_envelope(doc_id, root=DATA_ROOT):
    path = Path(root) / "syntheses" / f"{doc_id}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def write_envelope(envelope, root=DATA_ROOT):
    root = Path(root)
    doc_id = envelope["doc_id"]
    with _INDEX_LOCK:
        _write_json(root / "syntheses" / f"{doc_id}.json", envelope)
        index = load_index(root)
        for row in index["documents"]:
            if row["doc_id"] == doc_id:
                row["status"] = envelope["status"]
                row["template_version"] = envelope.get("template_version")
        _write_json(root / "index.json", index)


def get_or_create_token(root=DATA_ROOT):
    """Shared secret between the generated dashboard and the local server.

    The dashboard embeds it and sends it on every request; the server rejects
    requests without it, so other websites open in the browser cannot use the
    server even though it listens on localhost.
    """
    path = Path(root) / "server_token"
    with _INDEX_LOCK:
        if path.exists():
            return path.read_text(encoding="utf-8").strip()
        token = secrets.token_urlsafe(32)
        _atomic_write(path, token)
        return token


def list_library(root=DATA_ROOT):
    """Index rows newest first, each with its envelope (or None)."""
    rows = sorted(load_index(root)["documents"], key=lambda r: r["pasted_at"], reverse=True)
    return [dict(row, envelope=read_envelope(row["doc_id"], root)) for row in rows]
