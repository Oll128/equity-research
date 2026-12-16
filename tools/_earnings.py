"""
Earnings Call Tracker — config, storage paths and transcript segmentation (free, deterministic).

The user drops transcripts into data/ai_capital/earnings/<TICKER>/inbox/ named
<TICKER>_<YYYY>Q<N>.<pdf|docx|txt|md>. ingest_quarter() turns one into
quarters/<YYYYQN>/transcript.json: numbered speaker turns (S1..Sn) tagged with
section (prepared | qa) and role (operator | management | analyst), plus
analyst question → answer pairs (Q1..Qn). Every later step cites these ids.

PDF/DOCX go through Docling (ingest_paper.parse_with_docling); text files are read as-is.
"""

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import _ai_capital_store as store

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "workflows" / "ai-physical-capital" / "earnings_tracker.json"

_QA_MARKER = re.compile(r"^(question[- ]and[- ]answer(s)?( session)?|questions?\s*(and|&)\s*answers?|q\s*&\s*a( session)?)\s*:?$",
                        re.I)
_PREPARED_MARKER = re.compile(r"^(prepared remarks|presentation)\s*:?$", re.I)
_MGMT_HEADER = re.compile(r"^(company participants|corporate participants|executives|company representatives)\s*:?$", re.I)
_ANALYST_HEADER = re.compile(r"^(conference call participants|analysts|other participants)\s*:?$", re.I)
_NAME = r"[A-Z][A-Za-z.'’\-]*(?:\s+[A-Z][A-Za-z.'’\-]*){1,3}"
_SPEAKER_LINE = re.compile(rf"^(?P<name>{_NAME}|Operator)(?:\s+(?:--|–|—|-)\s+(?P<title>.+))?$")
_TITLE_SPLIT = re.compile(r"\s+(?:--|–|—|-)\s+")
_MGMT_TITLE = re.compile(r"chief|officer|ceo|cfo|coo|president|investor relations|treasurer|controller|chair", re.I)


# ---------- config + paths ----------

CONFIG_ENV = "EARNINGS_TRACKER_CONFIG"  # set by --config: a second dashboard (e.g. laser chips) keeps its own tickers


def config_path():
    return Path(os.environ.get(CONFIG_ENV) or CONFIG_PATH)


def load_config(path=None):
    return json.loads(Path(path or config_path()).read_text(encoding="utf-8"))


def tickers(cfg=None):
    return list((cfg or load_config())["tickers"])


def earnings_dir(root=store.DATA_ROOT):
    return Path(root) / "earnings"


def inbox_dir(ticker, root=store.DATA_ROOT):
    return earnings_dir(root) / ticker / "inbox"


def quarter_dir(ticker, quarter, root=store.DATA_ROOT):
    return earnings_dir(root) / ticker / "quarters" / quarter


def _read_json(path):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


# ---------- quarters ----------

def parse_filename(name, cfg=None):
    """'VRT_2026Q2.pdf' → ('VRT', '2026Q2', '.pdf'); anything else → None."""
    m = re.match((cfg or load_config())["filename_pattern"], name)
    if not m:
        return None
    return m["ticker"], f"{m['year']}Q{m['q']}", f".{m['ext']}"


def quarter_key(q):
    return int(q[:4]), int(q[5])


def sort_quarters(qs):
    return sorted(qs, key=quarter_key)


def prev_quarter(q):
    y, n = quarter_key(q)
    return f"{y - 1}Q4" if n == 1 else f"{y}Q{n - 1}"


def year_ago(q):
    y, n = quarter_key(q)
    return f"{y - 1}Q{n}"


def scan_inbox(ticker, root=store.DATA_ROOT, cfg=None):
    """([{quarter, path, ext}] oldest first, [problem strings])."""
    cfg = cfg or load_config()
    d = inbox_dir(ticker, root)
    found, problems = {}, []
    if not d.exists():
        return [], []
    for p in sorted(d.iterdir()):
        if p.name.startswith(".") or not p.is_file():
            continue
        parsed = parse_filename(p.name, cfg)
        if not parsed:
            problems.append(f"{p.name}: not named <TICKER>_<YYYY>Q<N>.<pdf|docx|txt|md> — skipped")
            continue
        t, q, ext = parsed
        if t != ticker:
            problems.append(f"{p.name}: ticker {t} is not {ticker} — skipped")
            continue
        if q in found:
            problems.append(f"{p.name}: a second file for {q} — using {found[q]['path'].name}")
            continue
        found[q] = {"quarter": q, "path": p, "ext": ext}
    return [found[q] for q in sort_quarters(found)], problems


# ---------- reading ----------

def _clean_markdown(md):
    out = []
    for line in md.splitlines():
        line = re.sub(r"<!--.*?-->", "", line)
        line = re.sub(r"^\s{0,3}#{1,6}\s*", "", line)
        line = re.sub(r"^\s*[-*]\s+(?=[A-Z])", "", line) if len(line) < 80 else line
        line = line.replace("**", "").replace("__", "")
        out.append(line.rstrip())
    return "\n".join(out)


def read_transcript_text(path, parser=None):
    path = Path(path)
    if path.suffix in (".txt", ".md"):
        return path.read_text(encoding="utf-8", errors="replace")
    if parser is None:
        import ingest_paper
        parser = ingest_paper.parse_with_docling
    return _clean_markdown(parser(path, ocr=False)["markdown"])


# ---------- segmentation ----------

def _participants(lines):
    """Names listed under 'Company Participants' / 'Conference Call Participants' blocks.
    Returns ({name: role}, {indices of the list lines}) so the lists are not read as speaker turns."""
    roles, used, mode, started = {}, set(), None, False
    for i, line in enumerate(lines):
        s = line.strip()
        header = "management" if _MGMT_HEADER.match(s) else "analyst" if _ANALYST_HEADER.match(s) else None
        if header:
            mode, started = header, False
            used.add(i)
            continue
        if mode is None:
            continue
        if not s:
            if started:
                mode = None
            continue
        name = _TITLE_SPLIT.split(s)[0].strip()
        if not re.fullmatch(_NAME, name):
            mode = None
            continue
        roles[name] = mode
        used.add(i)
        started = True
    return roles, used


def _speaker(line, known):
    s = line.strip().rstrip(":").strip()
    if not s or len(s.split()) > 14 or s[-1] in ".?!,;":
        return None
    m = _SPEAKER_LINE.match(s)
    if not m:
        return None
    name = m["name"]
    if known and name not in known and name != "Operator" and not m["title"]:
        # with a participant list, a bare unknown Name-like line is more likely a heading
        return None
    title = ", ".join(_TITLE_SPLIT.split(m["title"])) if m["title"] else None
    return name, title


def segment_transcript(text, management=()):
    lines = text.splitlines()
    known, block_lines = _participants(lines)
    # "Name: words" on one line — only for Operator and listed participants, so prose with a colon is not split.
    inline_re = re.compile(r"^(" + "|".join(map(re.escape, ["Operator", *known])) + r")\s*:\s+(.+)$")
    segs, cur, section, qa_seen = [], None, "prepared", False
    for i, line in enumerate(lines):
        if i in block_lines:
            continue
        s = line.strip()
        if _QA_MARKER.match(s):
            section, qa_seen = "qa", True
            cur = None
            continue
        if _PREPARED_MARKER.match(s):
            continue
        sp = _speaker(s, known)
        if sp:
            cur = {"speaker": sp[0], "title": sp[1], "section": section, "lines": []}
            segs.append(cur)
            continue
        inline = inline_re.match(s)
        if inline:
            cur = {"speaker": inline[1], "title": None, "section": section, "lines": [inline[2]]}
            segs.append(cur)
            continue
        if cur is not None:
            cur["lines"].append(line)
    segs = [s for s in segs if "".join(s["lines"]).strip()]
    warnings = []
    if not segs:
        body = text.strip()
        return {"segments": [{"id": "S1", "speaker": None, "title": None, "role": "unknown", "section": "unknown",
                              "text": body, "words": len(body.split())}],
                "qa_pairs": [], "participants": known, "qa_detected": False,
                "warnings": ["No speaker turns found — tone is computed on the whole text; Q&A not separated."]}

    if not qa_seen:  # no explicit marker: Q&A starts at the operator's first "question" turn
        start = next((i for i, s in enumerate(segs) if s["speaker"] == "Operator" and i > 0
                      and re.search(r"\bquestion", " ".join(s["lines"]), re.I)), None)
        if start is not None:
            qa_seen = True
            for s in segs[start:]:
                s["section"] = "qa"
        else:
            warnings.append("No Q&A section found — everything is treated as prepared remarks.")

    mgmt = set(management)
    prepared_speakers = {s["speaker"] for s in segs if s["section"] == "prepared"}
    out = []
    for n, s in enumerate(segs, 1):
        name, title = s["speaker"], s["title"] or ""
        if name == "Operator":
            role = "operator"
        elif name in mgmt:
            role = "management"
        elif name in known:
            role = known[name]
        elif re.search(r"analyst", title, re.I):
            role = "analyst"
        elif _MGMT_TITLE.search(title) or name in prepared_speakers:
            role = "management"
        elif mgmt:
            role = "analyst"
        else:
            role = "analyst" if s["section"] == "qa" else "management"
        body = "\n".join(l.strip() for l in s["lines"]).strip()
        body = re.sub(r"\n{2,}", "\n\n", body)
        out.append({"id": f"S{n}", "speaker": name, "title": s["title"], "role": role, "section": s["section"],
                    "text": body, "words": len(body.split())})
    return {"segments": out, "qa_pairs": qa_pairs(out), "participants": known, "qa_detected": qa_seen,
            "warnings": warnings}


def qa_pairs(segments):
    pairs, cur = [], None
    for s in segments:
        if s["section"] != "qa":
            continue
        if s["role"] == "analyst":
            cur = {"id": f"Q{len(pairs) + 1}", "analyst": s["speaker"], "question_seg": s["id"], "answer_segs": []}
            pairs.append(cur)
        elif s["role"] == "management" and cur is not None:
            cur["answer_segs"].append(s["id"])
        elif s["role"] == "operator":
            cur = None
    return pairs


# ---------- ingest ----------

def transcript_path(ticker, quarter, root=store.DATA_ROOT):
    return quarter_dir(ticker, quarter, root) / "transcript.json"


def load_transcript(ticker, quarter, root=store.DATA_ROOT):
    return _read_json(transcript_path(ticker, quarter, root))


def ingest_quarter(ticker, quarter, root=store.DATA_ROOT, parser=None, cfg=None, force=False):
    """Parse + segment one inbox file → transcript.json. Never raises; failures are recorded."""
    cfg = cfg or load_config()
    files = {f["quarter"]: f for f in scan_inbox(ticker, root, cfg)[0]}
    if quarter not in files:
        raise KeyError(f"No inbox file for {ticker} {quarter}")
    f = files[quarter]
    sha = hashlib.sha256(f["path"].read_bytes()).hexdigest()
    prev = load_transcript(ticker, quarter, root)
    if not force and prev and prev.get("status") == "ok" and prev.get("source_sha256") == sha:
        return prev
    out = {"ticker": ticker, "quarter": quarter, "source_file": f["path"].name, "source_sha256": sha,
           "ingested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "status": "ok", "error": None}
    try:
        text = read_transcript_text(f["path"], parser=parser)
        if not text.strip():
            raise ValueError("No text found — if this is a scanned PDF, convert it to text first.")
        seg = segment_transcript(text, management=cfg["tickers"].get(ticker, {}).get("management", []))
        out.update(seg, words=sum(s["words"] for s in seg["segments"]))
    except Exception as exc:  # unreadable PDFs, docling/model failures
        out.update(status="failed", error=f"{type(exc).__name__}: {exc}", segments=[], qa_pairs=[],
                   participants={}, qa_detected=False, warnings=[])
    store._write_json(transcript_path(ticker, quarter, root), out)
    return out
