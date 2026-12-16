"""
Shared SEC EDGAR helpers (free, official, no key) for the AI Physical Capital tools.

EDGAR's fair-access policy requires a descriptive User-Agent with contact details, else HTTP 403.
Every function takes an optional `get` (requests.get-compatible) so tests run offline.
"""

import os
import re
from datetime import date, datetime, timedelta

import requests

# SEC asks for a contact in the User-Agent: set SEC_IDENTITY="Your Name you@domain" in .env.
SEC_USER_AGENT = os.environ.get("SEC_IDENTITY") or "equity-research-tools admin@example.com"
HEADERS = {"User-Agent": SEC_USER_AGENT, "Accept-Encoding": "gzip, deflate"}
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/"
_EX991 = re.compile(r"(ex-?99[._-]?0?1\b|ex991|exhibit991|exhibit99-?1|ex99-?1)", re.I)
_ANNOUNCE = re.compile(r"announces?\s+(the\s+)?date\s+of\s+(its\s+)?\w+\s+quarter", re.I)
_LONG_DATE = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December)"
                        r"\s+(\d{1,2}),\s+(20\d\d)")


def _get(url, get=None, timeout=25):
    resp = (get or requests.get)(url, headers=HEADERS, timeout=timeout)
    if resp.status_code != 200:
        raise RuntimeError(f"EDGAR {resp.status_code} for {url}")
    return resp


def cik_for(ticker, get=None):
    for row in _get(TICKERS_URL, get).json().values():
        if row["ticker"].upper() == ticker.upper():
            return int(row["cik_str"])
    raise LookupError(f"{ticker} is not an EDGAR filer")


def eight_ks(cik, get=None):
    """8-K filings newest first: [{accession, filed (date), items, primary_document}]."""
    recent = _get(SUBMISSIONS_URL.format(cik=cik), get).json()["filings"]["recent"]
    out = []
    for form, filed, acc, doc, items in zip(recent["form"], recent["filingDate"], recent["accessionNumber"],
                                            recent["primaryDocument"], recent.get("items") or [""] * len(recent["form"])):
        if form == "8-K":
            out.append({"accession": acc, "filed": date.fromisoformat(filed), "items": items or "",
                        "primary_document": doc})
    return out


def exhibit_991(cik, accession, get=None):
    """(url, html) of the filing's press-release exhibit (Ex-99.1)."""
    base = ARCHIVE_URL.format(cik=cik, acc=accession.replace("-", ""))
    names = [i["name"] for i in _get(base + "index.json", get).json()["directory"]["item"]]
    name = next((n for n in names if _EX991.search(n) and n.lower().endswith((".htm", ".html"))), None)
    if not name:
        raise LookupError(f"no Ex-99.1 in {accession}")
    return base + name, _get(base + name, get).text


def quarter_end(quarter, fiscal_year_end_month=12):
    """'2026Q1' → the calendar date that fiscal quarter ends."""
    y, n = int(quarter[:4]), int(quarter[5])
    m = (fiscal_year_end_month + 3 * n - 1) % 12 + 1
    year = y if m <= fiscal_year_end_month else y - 1
    nxt = date(year + (m == 12), m % 12 + 1, 1)
    return nxt - timedelta(days=1)


def results_filing(filings, quarter, fiscal_year_end_month=12, window_days=100):
    """The first Item 2.02 8-K filed after the quarter ends (within the window) — its earnings release."""
    end = quarter_end(quarter, fiscal_year_end_month)
    hits = [f for f in filings if "2.02" in f["items"] and end < f["filed"] <= end + timedelta(days=window_days)]
    return min(hits, key=lambda f: f["filed"]) if hits else None


def announced_earnings_date(cik, get=None, filings=None):
    """The next results date if the company has announced it: an 8-K filed after its latest Item 2.02 whose
    Ex-99.1 'Announces Date of … Quarter' results. Returns {date, url, filed} or None."""
    filings = filings if filings is not None else eight_ks(cik, get)
    last = next((f for f in filings if "2.02" in f["items"]), None)
    for f in filings:
        if last and f["filed"] <= last["filed"]:
            break
        if "2.02" in f["items"]:
            continue
        try:
            url, html = exhibit_991(cik, f["accession"], get)
        except (LookupError, RuntimeError, KeyError):
            continue
        text = re.sub(r"<[^>]+>", " ", html)
        text = re.sub(r"&nbsp;|&#160;", " ", text)
        if not _ANNOUNCE.search(text):
            continue
        for m in _LONG_DATE.finditer(text[_ANNOUNCE.search(text).end():]):
            d = datetime.strptime(" ".join(m.groups()), "%B %d %Y").date()
            if d > f["filed"]:
                return {"date": d.isoformat(), "url": url, "filed": f["filed"].isoformat()}
    return None
