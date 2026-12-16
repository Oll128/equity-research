"""
Shared helpers for the AI Physical Capital "Institutional Analysis" page:
bank config, the discovered-items store, and relevance/attribution rules.

    data/ai_capital/institutional/
      items/<item_id>.json   {item_id, url, title, banks, provenance, published, discovered_at, via, text}
      index.json             {"items": [row without text], "seen_urls": [...]}
      views/<stamp>.json     build_institutional_view.py envelopes (+ latest.json)
"""

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import _ai_capital_store as store

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SOURCES_PATH = PROJECT_ROOT / "workflows" / "ai-physical-capital" / "institutional_sources.json"
PROVENANCES = ("bank-published", "press", "user-pdf")


def load_sources(path=SOURCES_PATH):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def bank_ids(sources=None):
    return [b["id"] for b in (sources or load_sources())["banks"]]


def bank_names(sources=None):
    return {b["id"]: b["name"] for b in (sources or load_sources())["banks"]}


def inst_dir(root=store.DATA_ROOT):
    return Path(root) / "institutional"


# ---------- URLs ----------

def normalise_url(url):
    p = urlsplit(url.strip())
    host = p.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    return urlunsplit(("https", host, p.path.rstrip("/") or "/", "", ""))


def item_id(url):
    return hashlib.sha256(normalise_url(url).encode()).hexdigest()[:12]


def host_matches(url, domains):
    host = urlsplit(url).netloc.lower().split(":")[0]
    return any(host == d or host.endswith("." + d) for d in domains)


# ---------- relevance ----------

def _term_re(term):
    return re.compile(r"(?<![A-Za-z])" + re.escape(term.strip()) + r"(?![A-Za-z])",
                      0 if term.strip().isupper() else re.I)


def mentions(text, terms):
    return [t for t in terms if _term_re(t).search(text or "")]


def attribute_banks(url, title, text, sources):
    """Banks an item belongs to: the bank whose domain hosts it, else every bank named in it."""
    for b in sources["banks"]:
        if host_matches(url, b["domains"]):
            return [b["id"]], "bank-published"
    blob = f"{title}\n{text}"
    return [b["id"] for b in sources["banks"] if mentions(blob, b["aliases"])], "press"


def is_cooling_relevant(title, text, sources):
    """A specific cooling term (CDU, liquid cooling, Vertiv…), or the bare word "cooling" at least
    `weak_cooling_min` times — plus a data-centre/AI context term."""
    blob = f"{title}\n{text}"
    weak = sum(len(_term_re(t).findall(blob)) for t in sources.get("weak_cooling_terms", []))
    cooling = bool(mentions(blob, sources["cooling_terms"])) or weak >= sources.get("weak_cooling_min", 2)
    return cooling and bool(mentions(blob, sources["context_terms"]))


def is_supply_chain_relevant(title, text, sources):
    """At least `supply_chain_min` distinct supply-chain terms (photonics/CPO, packaging, HBM, the
    tracked suppliers…) plus a data-centre/AI context term. Two terms, because one name-drop of
    Nvidia is not a supply-chain note."""
    blob = f"{title}\n{text}"
    hits = mentions(blob, sources.get("supply_chain_terms", []))
    return len(hits) >= sources.get("supply_chain_min", 2) and bool(mentions(blob, sources["context_terms"]))


def themes(title, text, sources):
    """Which chains an item is relevant to: subset of ["supply_chain", "cooling"] (empty = reject)."""
    out = []
    if is_supply_chain_relevant(title, text, sources):
        out.append("supply_chain")
    if is_cooling_relevant(title, text, sources):
        out.append("cooling")
    return out


def regate(sources, index, root=store.DATA_ROOT):
    """Drop stored items that no longer pass the gate (after a config change); refresh the
    themes of the rest. Returns the count dropped."""
    kept, dropped = [], 0
    for row in index["items"]:
        item = read_item(row["item_id"], root) or {}
        th = themes(item.get("title", ""), item.get("text", ""), sources)
        if th:
            row["themes"] = th
            kept.append(row)
        else:
            (inst_dir(root) / "items" / f"{row['item_id']}.json").unlink(missing_ok=True)
            dropped += 1
    index["items"] = kept
    return dropped


# ---------- store ----------

def load_index(root=store.DATA_ROOT):
    p = inst_dir(root) / "index.json"
    if not p.exists():
        return {"items": [], "seen_urls": []}
    return json.loads(p.read_text(encoding="utf-8"))


def save_index(index, root=store.DATA_ROOT):
    store._write_json(inst_dir(root) / "index.json", index)


def read_item(iid, root=store.DATA_ROOT):
    p = inst_dir(root) / "items" / f"{iid}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def upsert_item(item, index, root=store.DATA_ROOT):
    """Write the item; replace its index row. Returns True if it was new."""
    store._write_json(inst_dir(root) / "items" / f"{item['item_id']}.json", item)
    row = {k: v for k, v in item.items() if k != "text"}
    existed = any(r["item_id"] == item["item_id"] for r in index["items"])
    index["items"] = [r for r in index["items"] if r["item_id"] != item["item_id"]] + [row]
    return not existed


def mark_seen(url, index):
    n = normalise_url(url)
    if n not in index["seen_urls"]:
        index["seen_urls"].append(n)


def is_seen(url, index):
    return normalise_url(url) in set(index["seen_urls"])
