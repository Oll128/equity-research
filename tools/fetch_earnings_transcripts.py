"""
Fetch earnings-call transcripts from a licensed transcript API into the Earnings Call Tracker inbox,
plus each quarter's earnings release (8-K Item 2.02, Ex-99.1) from SEC EDGAR. Free of Claude calls.

    inbox/<TICKER>_<YYYY>Q<N>.md                  transcript rendered in the layout _earnings parses
    sources/<TICKER>_<YYYY>Q<N>.transcript.json   provider, fetched_at, sha256, turn count
    sources/<TICKER>_<YYYY>Q<N>_release.html      the company's own press release (primary source)
    sources/<TICKER>_<YYYY>Q<N>.release.json      EDGAR accession, filing date, URL

Providers (key in .env): alphavantage (ALPHAVANTAGE_API_KEY, free tier ~25 requests/day) — default;
fmp (FMP_API_KEY). Transcript sites are never scraped. A quarter that already has an inbox file
(fetched or hand-dropped) is skipped unless --force.

Usage:
    python tools/fetch_earnings_transcripts.py --ticker VRT --quarters 2026Q1,2026Q2,2026Q3
        [--provider alphavantage|fmp] [--force] [--no-releases]
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _ai_capital_store as store  # noqa: E402
import _earnings as er  # noqa: E402
import _edgar  # noqa: E402

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

AV_URL = "https://www.alphavantage.co/query"
FMP_URL = "https://financialmodelingprep.com/stable/earning-call-transcript"
AV_PAUSE_S = 2.0
KEYS = {"alphavantage": "ALPHAVANTAGE_API_KEY", "fmp": "FMP_API_KEY"}
_FMP_TURN = re.compile(r"^(?P<name>Operator|[A-Z][\w.'’\-]*(?:\s+[A-Za-z][\w.'’\-]*){0,4}):\s+(?P<text>.+)$")


def sources_dir(ticker, root=store.DATA_ROOT):
    return er.earnings_dir(root) / ticker / "sources"


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------- providers → [{speaker, title, content}] ----------

def _alphavantage(ticker, quarter, key, get):
    resp = get(AV_URL, params={"function": "EARNINGS_CALL_TRANSCRIPT", "symbol": ticker, "quarter": quarter,
                               "apikey": key}, timeout=60)
    if resp.status_code != 200:
        raise RuntimeError(f"Alpha Vantage HTTP {resp.status_code}")
    body = resp.json() or {}
    for k in ("Information", "Note", "Error Message"):  # rate limit / premium / bad symbol arrive as 200s
        if k in body:
            raise RuntimeError(f"Alpha Vantage: {body[k]}")
    return [{"speaker": t.get("speaker") or "", "title": t.get("title") or "", "content": t.get("content") or ""}
            for t in body.get("transcript") or []]


def _fmp(ticker, quarter, key, get):
    resp = get(FMP_URL, params={"symbol": ticker, "year": quarter[:4], "quarter": quarter[5], "apikey": key},
               timeout=60)
    if resp.status_code != 200:
        raise RuntimeError(f"FMP HTTP {resp.status_code}")
    body = resp.json()
    if isinstance(body, dict):
        raise RuntimeError(f"FMP: {body.get('Error Message') or body}")
    turns = []
    for line in ((body or [{}])[0].get("content") or "").splitlines():
        m = _FMP_TURN.match(line.strip())
        if m:
            turns.append({"speaker": m["name"], "title": "", "content": m["text"]})
        elif turns and line.strip():
            turns[-1]["content"] += "\n" + line.strip()
    return turns


PROVIDERS = {"alphavantage": _alphavantage, "fmp": _fmp}


# ---------- rendering ----------

def clean_name(name):
    """'Giordano (Gio) Albertazzi' → 'Giordano Albertazzi'; capitalised so _earnings recognises it as a speaker."""
    name = re.sub(r"\s*[(\[\"“].*?[)\]\"”]\s*", " ", name or "")
    name = " ".join(name.split())
    if name == "Operator" or re.fullmatch(er._NAME, name):
        return name
    return " ".join(w[:1].upper() + w[1:] for w in name.split())


def _roles(turns):
    """{name: 'management'|'analyst'}. Analysts: titled 'Analyst', or named by the operator when introducing a
    question; management: an executive title, or anyone else who speaks."""
    intro = " ".join(t["content"] for t in turns if t["speaker"] == "Operator" and re.search(r"question", t["content"], re.I))
    roles = {}
    for t in turns:
        name, title = t["speaker"], t["title"] or ""
        if name == "Operator" or name in roles:
            continue
        if re.search(r"analyst", title, re.I) or (not er._MGMT_TITLE.search(title) and name in intro):
            roles[name] = "analyst"
        elif er._MGMT_TITLE.search(title) or not title:
            roles[name] = "management"
        else:  # a title that is neither: a firm name, as some feeds give for analysts
            roles[name] = "analyst"
    return roles


def _qa_start(turns, roles):
    first = next((i for i, t in enumerate(turns) if roles.get(t["speaker"]) == "analyst"), None)
    if first is None:
        return None
    if first > 0 and turns[first - 1]["speaker"] == "Operator":
        return first - 1
    return first


def render_transcript(ticker, quarter, turns, company_name=None):
    turns = [dict(t, speaker=clean_name(t["speaker"])) for t in turns if (t.get("content") or "").strip()]
    roles = _roles(turns)
    titles = {}
    for t in turns:
        titles.setdefault(t["speaker"], (t["title"] or "").strip())

    def listing(role):
        return [f"{n} - {titles[n]}" if titles[n] and titles[n].lower() != "analyst" else n
                for n, r in roles.items() if r == role]

    out = [f"{company_name or ticker} ({ticker}) {quarter[4:]} {quarter[:4]} Earnings Call Transcript", ""]
    for header, role in (("Company Participants", "management"), ("Conference Call Participants", "analyst")):
        names = listing(role)
        if names:
            out += [header, *names, ""]
    qa = _qa_start(turns, roles)
    for i, t in enumerate(turns):
        if i == qa:
            out += ["Question-and-Answer Session", ""]
        out += [t["speaker"], t["content"].strip(), ""]
    return "\n".join(out).rstrip() + "\n"


# ---------- fetch ----------

def _inbox_file(ticker, quarter, root):
    d = er.inbox_dir(ticker, root)
    if not d.exists():
        return None
    return next((p for p in d.iterdir() if (er.parse_filename(p.name) or (None, None))[:2] == (ticker, quarter)), None)


def _write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")


def fetch_transcript(ticker, quarter, root=store.DATA_ROOT, provider="alphavantage", force=False, get=None,
                     company_name=None, symbol=None):
    res = {"ticker": ticker, "quarter": quarter, "provider": provider}
    existing = _inbox_file(ticker, quarter, root)
    if existing and not force:
        return dict(res, fetch_success=True, skipped=True, path=str(existing))
    key = os.getenv(KEYS[provider])
    if not key:
        return dict(res, fetch_success=False, error=f"{KEYS[provider]} not set in .env")
    try:
        turns = PROVIDERS[provider](symbol or ticker, quarter, key, get or requests.get)
    except Exception as exc:
        return dict(res, fetch_success=False, error=str(exc))
    if not any(t["content"].strip() for t in turns):
        return dict(res, fetch_success=False, error="empty transcript (call not covered by the provider yet?)")
    text = render_transcript(ticker, quarter, turns, company_name)
    if existing:
        existing.unlink()
    path = er.inbox_dir(ticker, root) / f"{ticker}_{quarter}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    side = {"ticker": ticker, "quarter": quarter, "provider": provider, "fetched_at": _now(), "turns": len(turns),
            **({"provider_symbol": symbol} if symbol and symbol != ticker else {}),
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "file": path.name}
    _write_json(sources_dir(ticker, root) / f"{ticker}_{quarter}.transcript.json", side)
    return dict(res, fetch_success=True, turns=len(turns), path=str(path))


def fetch_release(ticker, quarter, root=store.DATA_ROOT, fiscal_year_end_month=12, get=None, cik=None, filings=None):
    res = {"ticker": ticker, "quarter": quarter}
    try:
        cik = cik or _edgar.cik_for(ticker, get)
        filings = filings if filings is not None else _edgar.eight_ks(cik, get)
        f = _edgar.results_filing(filings, quarter, fiscal_year_end_month)
        if not f:
            return dict(res, fetch_success=False, error="no Item 2.02 8-K after the quarter end yet")
        url, html = _edgar.exhibit_991(cik, f["accession"], get)
    except Exception as exc:
        return dict(res, fetch_success=False, error=str(exc))
    d = sources_dir(ticker, root)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{ticker}_{quarter}_release.html").write_text(html, encoding="utf-8")
    meta = {"ticker": ticker, "quarter": quarter, "accession": f["accession"], "filed": f["filed"].isoformat(),
            "url": url, "fetched_at": _now()}
    _write_json(d / f"{ticker}_{quarter}.release.json", meta)
    return dict(res, fetch_success=True, **meta)


def load_sources(ticker, root=store.DATA_ROOT):
    """{quarter: {'transcript': sidecar|None, 'release': sidecar|None}} for the dashboard."""
    d, out = sources_dir(ticker, root), {}
    if not d.exists():
        return out
    for p in d.glob(f"{ticker}_*Q?.*.json"):
        quarter, kind = p.name[len(ticker) + 1:].split(".")[:2]
        try:
            out.setdefault(quarter, {"transcript": None, "release": None})[kind] = json.loads(p.read_text("utf-8"))
        except (ValueError, KeyError):
            continue
    return out


def main(argv=None, root=store.DATA_ROOT):
    p = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    p.add_argument("--ticker", required=True)
    p.add_argument("--quarters", required=True, help="comma-separated, e.g. 2026Q1,2026Q2")
    p.add_argument("--provider", choices=sorted(PROVIDERS), default="alphavantage")
    p.add_argument("--force", action="store_true", help="re-fetch even if an inbox file exists")
    p.add_argument("--no-releases", action="store_true", help="skip the EDGAR earnings releases")
    p.add_argument("--symbol", help="provider symbol if it differs from the tracker ticker (e.g. a US ADR)")
    p.add_argument("--config", help="tracker config JSON (default: the AI Physical Capital one)")
    a = p.parse_args(argv)
    if a.config:
        os.environ[er.CONFIG_ENV] = str(Path(a.config).resolve())
    cfg = er.load_config()
    tcfg = cfg["tickers"].get(a.ticker, {})
    quarters = er.sort_quarters(q.strip().upper() for q in a.quarters.split(",") if q.strip())
    cik = filings = None
    if not a.no_releases:
        try:
            cik = _edgar.cik_for(a.ticker)
            filings = _edgar.eight_ks(cik)
        except Exception as exc:
            print(f"EDGAR unavailable: {exc}")
    failed = 0
    for i, q in enumerate(quarters):
        if i and a.provider == "alphavantage":
            time.sleep(AV_PAUSE_S)  # free tier also has a 1 request/second burst limit, answered as a 200 "Information"
        r = fetch_transcript(a.ticker, q, root, a.provider, a.force, company_name=tcfg.get("name"), symbol=a.symbol)
        failed += not r["fetch_success"]
        print(f"{q} transcript: " + ("skipped (inbox file exists; --force to re-fetch)" if r.get("skipped") else
                                     f"{r['turns']} turns → {r['path']}" if r["fetch_success"] else f"FAILED — {r['error']}"))
        if cik:
            rel = fetch_release(a.ticker, q, root, tcfg.get("fiscal_year_end_month", 12), cik=cik, filings=filings)
            print(f"{q} release:    " + (f"8-K {rel['accession']} filed {rel['filed']}" if rel["fetch_success"]
                                         else f"unavailable — {rel['error']}"))
    if not failed:
        print(f"Next: python tools/earnings_tracker.py ingest --ticker {a.ticker}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
