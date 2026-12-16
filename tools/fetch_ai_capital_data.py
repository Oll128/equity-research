"""
Fetch stock data and the social feed for the AI Physical Capital dashboard.

Writes:
    .tmp/ai_capital_stock_data_<DATE>.json   {date, stocks: {TICKER: fetch_ticker_data result + next_earnings
                                              + fundamentals (_fundamentals.py, for the six analysis blocks)}}
    .tmp/ai_capital_feed_<DATE>.json         {date, accounts, keywords, fetch_success, error, items}

The feed reads ingest.accounts / ingest.keywords from tools/ai_capital_universe.json.
Both lists are empty until the RAG step is designed, so the feed is empty by default.

Usage:
    python tools/fetch_ai_capital_data.py [--date YYYY-MM-DD]
"""

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _edgar  # noqa: E402
import _debt_ladder  # noqa: E402
import _fundamentals  # noqa: E402
import _sec_financials  # noqa: E402
import fetch_stock_data  # noqa: E402
import scrape_keyword_tweets  # noqa: E402
import scrape_user_tweets  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UNIVERSE_PATH = PROJECT_ROOT / "tools" / "ai_capital_universe.json"
TMP_DIR = PROJECT_ROOT / ".tmp"
FEED_WINDOW_DAYS = 7


def load_universe(path=UNIVERSE_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _yahoo_earnings_dates(symbol):
    import yfinance as yf
    df = yf.Ticker(symbol).get_earnings_dates(limit=8)
    return [] if df is None else [ts.date() for ts in df.index]


def _edgar_confirmed_tickers():
    """EDGAR confirmation is only looked up for Earnings Call Tracker tickers (a few requests each)."""
    try:
        import _earnings as er
        return set(er.tickers())
    except Exception:
        return set()


def _edgar_announced(symbol):
    if symbol not in _edgar_confirmed_tickers():
        return None
    return _edgar.announced_earnings_date(_edgar.cik_for(symbol))


def next_earnings(symbol, today=None, dates=_yahoo_earnings_dates, announced=_edgar_announced):
    """{date, status: estimated|confirmed, source, url} for the next results date, or None.
    Yahoo's date is treated as an estimate; it becomes confirmed when the company's own 8-K announces it."""
    today = today or date.today()
    try:
        conf = announced(symbol)
    except Exception:
        conf = None
    if conf and date.fromisoformat(conf["date"]) >= today:
        return {"date": conf["date"], "status": "confirmed", "source": "company 8-K (SEC EDGAR)", "url": conf["url"]}
    try:
        upcoming = sorted(d for d in dates(symbol) if d >= today)
    except Exception:
        return None
    if not upcoming:
        return None
    return {"date": upcoming[0].isoformat(), "status": "estimated", "source": "Yahoo Finance", "url": None}


def fundamentals_with_sec(symbol, yahoo=_fundamentals.fetch_fundamentals, sec=_sec_financials.fetch):
    """Yahoo fundamentals, with statement lines replaced by as-reported SEC XBRL figures for US filers.

    Listings with an exchange suffix (SU.PA, 6367.T, 3017.TW) are not SEC filers, so they skip the lookup.
    Foreign companies filing IFRS (e.g. TSM) have no us-gaap facts; `sec` then fails and Yahoo stands.
    Applied to rivals too, so rival medians use the same definitions as the stock they benchmark.
    """
    y = yahoo(symbol)
    if "." in symbol:
        return y
    return _sec_financials.overlay(y, sec(symbol))


def fetch_stocks(universe, fetch=fetch_stock_data.fetch_ticker_data, earnings=next_earnings,
                 fundamentals=fundamentals_with_sec, debt_ladder=_debt_ladder.fetch_debt_ladder):
    stocks = {}
    supply = (universe.get("supply_chain") or {}).get("tickers", [])
    # Debt-maturity ladder (10-K via EdgarTools) only for cooling tickers flagged "sec_filer": true.
    ladder_for = {t["ticker"] for t in universe["tickers"] if t.get("sec_filer")}
    for t in universe["tickers"] + supply:
        symbol = t["ticker"]
        try:
            stocks[symbol] = fetch(symbol, news_tier="tier1", period="1y")  # 1y: enough sessions for the 200-day SMA
        except Exception as exc:
            stocks[symbol] = {"ticker": symbol, "fetch_success": False, "error": str(exc)}
            continue
        if earnings:
            stocks[symbol]["next_earnings"] = earnings(symbol)
        if fundamentals:
            stocks[symbol]["fundamentals"] = fundamentals(symbol)  # degrades to {"fetch_success": False, ...}
        if debt_ladder and symbol in ladder_for:
            stocks[symbol]["debt_ladder"] = debt_ladder(symbol)  # degrades the same way
    return stocks


def fetch_rivals(universe, fetch=fetch_stock_data.fetch_ticker_data, fundamentals=fundamentals_with_sec):
    """Price data + fundamentals for each tracked stock's named rivals (ticker cfg "rivals"), keyed by symbol.

    Rivals are benchmark inputs only: they are stored apart from `stocks` so they never become dashboard pages.
    """
    supply = (universe.get("supply_chain") or {}).get("tickers", [])
    wanted = sorted({r for t in universe["tickers"] + supply for r in t.get("rivals", [])})
    out = {}
    for symbol in wanted:
        try:
            out[symbol] = fetch(symbol, news_tier="tier1", period="5d")
        except Exception as exc:
            out[symbol] = {"ticker": symbol, "fetch_success": False, "error": str(exc)}
            continue
        if fundamentals:
            out[symbol]["fundamentals"] = fundamentals(symbol)
    return out


def _read_tweets(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f).get("tweets", [])


def _item(tweet, via):
    return {
        "via": via,
        "text": tweet.get("text", ""),
        "username": tweet.get("username", ""),
        "created_at": tweet.get("created_at", ""),
        "url": tweet.get("url", ""),
        "engagement_score": tweet.get("engagement_score", 0) or 0,
    }


def fetch_feed(universe, run_date, user_scraper=scrape_user_tweets.main,
               keyword_scraper=scrape_keyword_tweets.main, tmp_dir=TMP_DIR):
    ingest = universe.get("ingest", {})
    accounts = ingest.get("accounts", [])
    keywords = ingest.get("keywords", [])
    items, errors = [], []

    for handle in accounts:
        try:
            items += [_item(t, f"@{handle}") for t in _read_tweets(user_scraper(handle))]
        except (Exception, SystemExit) as exc:
            errors.append(f"@{handle}: {exc or 'scraper exited'}")

    since = (run_date - timedelta(days=FEED_WINDOW_DAYS)).isoformat()
    until = (run_date + timedelta(days=1)).isoformat()
    for query in keywords:
        slug = "ai_capital_" + re.sub(r"[^a-z0-9]+", "_", query.lower()).strip("_")
        out_path = os.path.join(tmp_dir, f"tweets_{slug}_{run_date.isoformat()}.json")
        try:
            keyword_scraper(query, since, until, 20, slug, out_path)
            items += [_item(t, f'"{query}"') for t in _read_tweets(out_path)]
        except (Exception, SystemExit) as exc:
            errors.append(f'"{query}": {exc or "scraper exited"}')

    items.sort(key=lambda i: i["engagement_score"], reverse=True)
    return {
        "date": run_date.isoformat(),
        "accounts": accounts,
        "keywords": keywords,
        "fetch_success": not errors,
        "error": "; ".join(errors) or None,
        "items": items,
    }


def _write(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)


def main(run_date=None, tmp_dir=TMP_DIR, universe_path=UNIVERSE_PATH,
         fetch=fetch_stock_data.fetch_ticker_data, earnings=next_earnings,
         fundamentals=fundamentals_with_sec, debt_ladder=_debt_ladder.fetch_debt_ladder, user_scraper=scrape_user_tweets.main, keyword_scraper=scrape_keyword_tweets.main):
    run_date = run_date or date.today()
    os.makedirs(tmp_dir, exist_ok=True)
    universe = load_universe(universe_path)

    stocks = fetch_stocks(universe, fetch=fetch, earnings=earnings, fundamentals=fundamentals,
                          debt_ladder=debt_ladder)
    rivals = fetch_rivals(universe, fetch=fetch, fundamentals=fundamentals)
    stock_path = os.path.join(tmp_dir, f"ai_capital_stock_data_{run_date.isoformat()}.json")
    _write(stock_path, {"date": run_date.isoformat(), "stocks": stocks, "rivals": rivals})

    feed = fetch_feed(universe, run_date, user_scraper, keyword_scraper, tmp_dir)
    feed_path = os.path.join(tmp_dir, f"ai_capital_feed_{run_date.isoformat()}.json")
    _write(feed_path, feed)

    ok = sum(1 for s in stocks.values() if s.get("fetch_success"))
    print(f"Stocks: {ok}/{len(stocks)} fetched → {stock_path}")
    print(f"Feed: {len(feed['items'])} items"
          + (f" (errors: {feed['error']})" if feed["error"] else "") + f" → {feed_path}")
    return stock_path, feed_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--date", help="Run date YYYY-MM-DD (default: today)")
    args = parser.parse_args()
    main(datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else None)
