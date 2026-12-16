"""
Fetch recent headlines for the cooling-chain names from NewsAPI (free developer tier).

Yahoo returns no news for most cooling tickers, which left the Cooling Outlook's news
check comparing claims against supply-chain headlines. This pulls up to TOP_N
headlines per cooling name for the last WINDOW_DAYS days. It ranks them by publisher
tier (tools/_publishers.py) and then by recency, and writes them in the same shape
ingest_paper.index_news reads.

Conglomerates (Schneider, Eaton, JCI, Carrier, Daikin, Delta, Trane) are narrowed to
data-centre / cooling stories; otherwise their news is mostly unrelated businesses.

Usage:
    python tools/fetch_cooling_news.py [--date YYYY-MM-DD]
Output:
    .tmp/ai_capital_cooling_news_<DATE>.json
        {"date", "fetched_at", "tickers": {T: [{title, link, publisher, published}]}, "errors": {T: msg}}

One request per ticker (12/day). The NewsAPI developer tier allows 100/day and 1 month of history.
"""

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from _publishers import publisher_tier  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TMP_DIR = PROJECT_ROOT / ".tmp"
UNIVERSE_PATH = PROJECT_ROOT / "tools" / "ai_capital_universe.json"
ENDPOINT = "https://newsapi.org/v2/everything"
WINDOW_DAYS = 30
TOP_N = 6
JUNK_PUBLISHERS = ("dealcatcher", "slickdeals", "huffpost")  # shopping/lifestyle pages that match product names

DC = '("data center" OR "data centre" OR "data centers" OR "liquid cooling" OR cooling OR chiller OR thermal)'
# (query, aliases). NewsAPI matches the query against title + description only; a headline is kept only
# if an alias also appears there, which drops articles that merely mention the name in passing.
QUERIES = {
    "VRT": ('"Vertiv"', ["vertiv"]),
    "SU.PA": (f'"Schneider Electric" AND {DC}', ["schneider"]),
    "ETN": (f'"Eaton" AND {DC}', ["eaton"]),
    "NVT": ('"nVent"', ["nvent"]),
    "AAON": ('"AAON" OR "BasX"', ["aaon", "basx"]),
    "TT": (f'"Trane" AND {DC}', ["trane"]),
    "JCI": (f'"Johnson Controls" AND {DC}', ["johnson controls"]),
    "CARR": (f'"Carrier Global" OR ("Carrier" AND (chiller OR HVAC OR "data center"))', ["carrier"]),
    "6367.T": (f'"Daikin" AND {DC}', ["daikin"]),
    "3017.TW": ('"Asia Vital Components" OR ("AVC" AND ("cold plate" OR "liquid cooling"))',
                ["asia vital", "avc"]),
    "3324.TWO": ('"Auras Technology" OR ("Auras" AND ("cold plate" OR "liquid cooling" OR thermal))', ["auras"]),
    "2308.TW": (f'"Delta Electronics" AND {DC}', ["delta electronics", "delta"]),
}


def load_key(env_path=PROJECT_ROOT / ".env"):
    if os.environ.get("NEWSAPI_KEY"):
        return os.environ["NEWSAPI_KEY"]
    if not os.path.exists(env_path):
        return None
    for line in open(env_path, encoding="utf-8"):
        k, _, v = line.strip().partition("=")
        if k.strip() == "NEWSAPI_KEY":
            return v.strip().strip("'\"")
    return None


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "ai-capital-dashboard/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_ticker(query, run_date, api_key, get=_get, aliases=()):
    """Returns (items, error). Items are normalised and ranked; at most TOP_N."""
    params = {"q": query, "from": (run_date - timedelta(days=WINDOW_DAYS)).isoformat(),
              "to": run_date.isoformat(), "language": "en", "sortBy": "publishedAt",
              "pageSize": 50, "searchIn": "title,description", "apiKey": api_key}
    try:
        data = get(ENDPOINT + "?" + urllib.parse.urlencode(params))
    except Exception as e:  # network / HTTP error: record it, don't abort the run
        return [], f"{type(e).__name__}: {e}"
    if data.get("status") != "ok":
        return [], f"NewsAPI {data.get('status')}: {data.get('message', '')}"
    return rank(data.get("articles") or [], aliases), None


def rank(articles, aliases=()):
    seen, items = set(), []
    for a in articles:
        title = (a.get("title") or "").strip()
        key = title.lower()
        if not title or title == "[Removed]" or key in seen:
            continue
        text = f"{title} {a.get('description') or ''}".lower()
        if aliases and not any(al in text for al in aliases):
            continue
        publisher = ((a.get("source") or {}).get("name") or "").lower()
        if any(junk in publisher for junk in JUNK_PUBLISHERS):
            continue
        seen.add(key)
        items.append({"title": title, "link": a.get("url"),
                      "publisher": (a.get("source") or {}).get("name") or "unknown",
                      "published": (a.get("publishedAt") or "")[:10] or None})
    # Most authoritative first, then newest.
    items.sort(key=lambda n: n["published"] or "", reverse=True)
    items.sort(key=lambda n: publisher_tier(n["publisher"]))
    return items[:TOP_N]


def main(run_date=None, tmp_dir=TMP_DIR, api_key=None, get=_get):
    run_date = run_date or date.today()
    api_key = api_key or load_key()
    out = {"date": run_date.isoformat(), "fetched_at": datetime.now(timezone.utc).isoformat(),
           "tickers": {}, "errors": {}}
    if not api_key:
        out["errors"]["*"] = "NEWSAPI_KEY not set"
    else:
        for ticker, (query, aliases) in QUERIES.items():
            items, err = fetch_ticker(query, run_date, api_key, get, aliases)
            out["tickers"][ticker] = items
            if err:
                out["errors"][ticker] = err
    os.makedirs(tmp_dir, exist_ok=True)
    path = Path(tmp_dir) / f"ai_capital_cooling_news_{run_date.isoformat()}.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    n = sum(len(v) for v in out["tickers"].values())
    print(f"Cooling news: {n} headlines across {sum(1 for v in out['tickers'].values() if v)} names"
          + (f" (errors: {out['errors']})" if out["errors"] else "") + f" → {path}")
    return str(path)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Fetch cooling-chain headlines from NewsAPI.")
    p.add_argument("--date", help="Run date YYYY-MM-DD (default: today)")
    a = p.parse_args()
    main(datetime.strptime(a.date, "%Y-%m-%d").date() if a.date else None)
