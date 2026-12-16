"""
Fetch 6-month price history, financial data, and news for stock tickers.
Uses yfinance (no API key needed).

Usage:
    python tools/fetch_stock_data.py .tmp/ticker_analysis_2026-04-05.json
    python tools/fetch_stock_data.py .tmp/ticker_analysis_2026-04-05.json --news-tier tier1
    python tools/fetch_stock_data.py --ticker AAPL
    python tools/fetch_stock_data.py --ticker AAPL --news-tier tier1
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone

import yfinance as yf

# TIER1_PUBLISHERS list lives in tools/_publishers.py so news-scraping tools share it.
from _publishers import TIER1_PUBLISHERS, is_tier1_publisher  # noqa: F401


# --- Direct Yahoo query-API fallback -------------------------------------
# yfinance authenticates by fetching a crumb from the apex host
# `finance.yahoo.com`. In some environments (seen 2026-07-08) curl_cffi's
# resolver cannot resolve that host — every yfinance call dies with
# "curl: (6) Could not resolve host: finance.yahoo.com" — even though the
# data hosts `query1/query2.finance.yahoo.com` and `fc.yahoo.com` resolve
# fine. This fallback talks to those working hosts directly, reproducing the
# exact dict schema fetch_ticker_data returns so downstream tools are
# unaffected. See workflows/social-tracking/aleabitoreddit_tweet_tracker.md.

_YAHOO_QUERY = "https://query1.finance.yahoo.com"
_yahoo_session = None
_yahoo_crumb = None


def _get_yahoo_session():
    """Lazily build a crumb-authenticated curl_cffi session against the
    working query hosts. Cached across tickers. Returns (session, crumb)."""
    global _yahoo_session, _yahoo_crumb
    if _yahoo_session is not None:
        return _yahoo_session, _yahoo_crumb
    from curl_cffi import requests as cr
    session = cr.Session(impersonate="chrome")
    # Prime cookies (fc.yahoo.com 404s but sets the consent cookie we need).
    try:
        session.get("https://fc.yahoo.com", timeout=30)
    except Exception:
        pass
    crumb = session.get(f"{_YAHOO_QUERY}/v1/test/getcrumb", timeout=30).text.strip()
    _yahoo_session, _yahoo_crumb = session, crumb
    return session, crumb


def _raw(node):
    """Unwrap Yahoo's {"raw": x, "fmt": ...} value objects."""
    if isinstance(node, dict):
        return node.get("raw")
    return node


def _fetch_direct(symbol, news_tier=None, period="6mo"):
    """Fetch price history, financials, and news straight from Yahoo's query
    API, bypassing yfinance's broken apex-host crumb flow. Same schema as
    fetch_ticker_data()."""
    session, crumb = _get_yahoo_session()

    # Daily price history from the chart endpoint (default 6 months).
    chart = session.get(
        f"{_YAHOO_QUERY}/v8/finance/chart/{symbol}",
        params={"range": period, "interval": "1d"},
        timeout=30,
    ).json()
    result = (chart.get("chart", {}).get("result") or [None])[0]
    if not result or not result.get("timestamp"):
        return {"ticker": symbol, "fetch_success": False, "error": "No price data found"}

    ts = result["timestamp"]
    quote = result["indicators"]["quote"][0]
    closes = quote.get("close", [])
    volumes = quote.get("volume", [])
    dates, close_out, vol_out = [], [], []
    for i, epoch in enumerate(ts):
        c = closes[i] if i < len(closes) else None
        if c is None:
            continue
        dates.append(datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%d"))
        close_out.append(round(c, 2))
        vol_out.append(volumes[i] if i < len(volumes) else None)
    if not close_out:
        return {"ticker": symbol, "fetch_success": False, "error": "No price data found"}
    price_history = {"dates": dates, "close": close_out, "volume": vol_out}

    meta = result.get("meta", {})

    # Fundamentals from quoteSummary (needs the crumb).
    modules = "price,summaryDetail,defaultKeyStatistics,financialData,assetProfile"
    info = {}
    try:
        qs = session.get(
            f"{_YAHOO_QUERY}/v10/finance/quoteSummary/{symbol}",
            params={"modules": modules, "crumb": crumb},
            timeout=30,
        ).json()
        info = (qs.get("quoteSummary", {}).get("result") or [{}])[0] or {}
    except Exception:
        info = {}
    price_mod = info.get("price", {}) or {}
    detail = info.get("summaryDetail", {}) or {}
    keystats = info.get("defaultKeyStatistics", {}) or {}
    fin = info.get("financialData", {}) or {}
    profile = info.get("assetProfile", {}) or {}

    current_price = _raw(fin.get("currentPrice")) or _raw(price_mod.get("regularMarketPrice")) \
        or meta.get("regularMarketPrice")
    previous_close = _raw(detail.get("previousClose")) or _raw(price_mod.get("regularMarketPreviousClose")) \
        or meta.get("chartPreviousClose")
    day_change_pct = None
    if current_price and previous_close and previous_close > 0:
        day_change_pct = round((current_price - previous_close) / previous_close * 100, 2)

    financials = {
        "company_name": price_mod.get("shortName") or price_mod.get("longName")
        or meta.get("shortName") or symbol,
        "current_price": current_price,
        "previous_close": previous_close,
        "day_change_pct": day_change_pct,
        "market_cap": _raw(price_mod.get("marketCap")) or _raw(detail.get("marketCap")),
        "pe_ratio": _raw(detail.get("trailingPE")),
        "forward_pe": _raw(detail.get("forwardPE")),
        "eps": _raw(keystats.get("trailingEps")),
        "revenue": _raw(fin.get("totalRevenue")),
        "revenue_growth": _raw(fin.get("revenueGrowth")),
        "profit_margin": _raw(fin.get("profitMargins")) or _raw(keystats.get("profitMargins")),
        "fifty_two_week_high": _raw(detail.get("fiftyTwoWeekHigh")) or meta.get("fiftyTwoWeekHigh"),
        "fifty_two_week_low": _raw(detail.get("fiftyTwoWeekLow")) or meta.get("fiftyTwoWeekLow"),
        "avg_volume": _raw(detail.get("averageVolume")),
        "beta": _raw(detail.get("beta")) or _raw(keystats.get("beta")),
        "sector": profile.get("sector"),
        "industry": profile.get("industry"),
        "currency": price_mod.get("currency") or meta.get("currency"),
        "financial_currency": price_mod.get("financialCurrency")
        or fin.get("financialCurrency"),
    }

    # News from the search endpoint.
    news = []
    try:
        search = session.get(
            f"{_YAHOO_QUERY}/v1/finance/search",
            params={"q": symbol, "newsCount": 10, "quotesCount": 0},
            timeout=30,
        ).json()
        news_raw = search.get("news", []) or []
        max_news = 5 if news_tier == "tier1" else 3
        for article in news_raw:
            publisher = article.get("publisher", "Unknown")
            if news_tier == "tier1" and not is_tier1_publisher(publisher):
                continue
            pub_ts = article.get("providerPublishTime")
            published = ""
            if pub_ts:
                published = datetime.fromtimestamp(pub_ts, tz=timezone.utc).strftime("%Y-%m-%d")
            news.append({
                "title": article.get("title", "Untitled"),
                "link": article.get("link", ""),
                "publisher": publisher,
                "published": published,
            })
            if len(news) >= max_news:
                break
    except Exception:
        news = []

    return {
        "ticker": symbol,
        "price_history": price_history,
        "financials": financials,
        "news": news,
        "fetch_success": True,
        "error": None,
    }


def fetch_ticker_data(symbol, news_tier=None, period="6mo"):
    """Fetch price history, financials, and news for a single ticker.

    news_tier: None (default, keep top 3 unfiltered) or "tier1" (filter to
    Tier-1 financial press, keep up to 5 matching articles).
    period: Yahoo range string for the price history (default "6mo").
    """
    try:
        return _fetch_via_yfinance(symbol, news_tier=news_tier, period=period)
    except Exception as exc:
        # yfinance's crumb flow can fail on the apex host in some networks;
        # fall back to the direct query API which uses only working hosts.
        print(f"    yfinance path failed ({exc}); using direct query API", file=sys.stderr)
        return _fetch_direct(symbol, news_tier=news_tier, period=period)


def _fetch_via_yfinance(symbol, news_tier=None, period="6mo"):
    """Original yfinance implementation. Raises on network/crumb failure."""
    ticker = yf.Ticker(symbol)

    # Price history (default 6 months)
    hist = ticker.history(period=period)
    if hist.empty:
        return {"ticker": symbol, "fetch_success": False, "error": "No price data found"}

    price_history = {
        "dates": hist.index.strftime("%Y-%m-%d").tolist(),
        "close": [round(p, 2) for p in hist["Close"].tolist()],
        "volume": hist["Volume"].tolist(),
    }

    # Financial data from .info
    info = ticker.info or {}
    current_price = info.get("currentPrice") or info.get("regularMarketPrice")
    previous_close = info.get("previousClose")
    day_change_pct = None
    if current_price and previous_close and previous_close > 0:
        day_change_pct = round((current_price - previous_close) / previous_close * 100, 2)

    financials = {
        "company_name": info.get("shortName") or info.get("longName") or symbol,
        "current_price": current_price,
        "previous_close": previous_close,
        "day_change_pct": day_change_pct,
        "market_cap": info.get("marketCap"),
        "pe_ratio": info.get("trailingPE"),
        "forward_pe": info.get("forwardPE"),
        "eps": info.get("trailingEps"),
        "revenue": info.get("totalRevenue"),
        "revenue_growth": info.get("revenueGrowth"),
        "profit_margin": info.get("profitMargins"),
        "fifty_two_week_high": info.get("fiftyTwoWeekHigh"),
        "fifty_two_week_low": info.get("fiftyTwoWeekLow"),
        "avg_volume": info.get("averageVolume"),
        "beta": info.get("beta"),
        "sector": info.get("sector"),
        "industry": info.get("industry"),
        "currency": info.get("currency"),
        "financial_currency": info.get("financialCurrency"),
    }

    # News
    news_raw = ticker.news or []
    news = []
    max_news = 5 if news_tier == "tier1" else 3
    candidates = news_raw if news_tier == "tier1" else news_raw[:3]
    for article in candidates:
        content = article.get("content", {}) if isinstance(article, dict) else {}
        pub_date = content.get("pubDate", "")
        publisher = content.get("provider", {}).get(
            "displayName", article.get("publisher", "Unknown"))
        if news_tier == "tier1" and not is_tier1_publisher(publisher):
            continue
        news.append({
            "title": content.get("title", article.get("title", "Untitled")),
            "link": content.get("canonicalUrl", {}).get("url", article.get("link", "")),
            "publisher": publisher,
            "published": pub_date[:10] if pub_date else "",
        })
        if len(news) >= max_news:
            break

    return {
        "ticker": symbol,
        "price_history": price_history,
        "financials": financials,
        "news": news,
        "fetch_success": True,
        "error": None,
    }


def main(input_path, news_tier=None, period="6mo"):
    with open(input_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    tickers_to_fetch = data.get("tickers_to_fetch", [])
    date = data.get("date", "unknown")

    if not tickers_to_fetch:
        print("No tickers to fetch.")

    stocks = {}
    for symbol in tickers_to_fetch:
        print(f"Fetching {symbol}...", end=" ", flush=True)
        try:
            result = fetch_ticker_data(symbol, news_tier=news_tier, period=period)
            stocks[symbol] = result
            if result["fetch_success"]:
                price = result["financials"].get("current_price", "N/A")
                print(f"OK (${price})")
            else:
                print(f"SKIP ({result['error']})")
        except Exception as e:
            stocks[symbol] = {
                "ticker": symbol,
                "fetch_success": False,
                "error": str(e),
            }
            print(f"FAIL ({e})")

    output = {
        "date": date,
        "stocks": stocks,
        "ticker_tweets": data.get("top_ticker_tweets", []),
        "all_tweets": data.get("all_tweets", []),
        "username": data.get("username", "unknown"),
    }

    tmp_dir = os.path.dirname(input_path)
    output_path = os.path.join(tmp_dir, f"stock_data_{date}.json")

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    success = sum(1 for s in stocks.values() if s.get("fetch_success"))
    print(f"\nFetched {success}/{len(tickers_to_fetch)} tickers successfully")
    print(f"Saved to {output_path}")
    return output_path


def main_single_ticker(symbol, news_tier=None, period="6mo"):
    """Fetch data for a single ticker and save to .tmp/."""
    print(f"Fetching {symbol}...", end=" ", flush=True)
    try:
        result = fetch_ticker_data(symbol, news_tier=news_tier, period=period)
        if result["fetch_success"]:
            price = result["financials"].get("current_price", "N/A")
            print(f"OK (${price})")
        else:
            print(f"SKIP ({result['error']})")
            sys.exit(1)
    except Exception as e:
        print(f"FAIL ({e})")
        sys.exit(1)

    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    output = {
        "date": date,
        "ticker": symbol,
        "stocks": {symbol: result},
    }

    os.makedirs(".tmp", exist_ok=True)
    output_path = f".tmp/stock_data_{symbol}_{date}.json"
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    print(f"Saved to {output_path}")
    return output_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Fetch yfinance price/financials/news for tickers.")
    parser.add_argument("input_path", nargs="?", default=None,
                        help="Path to ticker_analysis_*.json (omit when using --ticker)")
    parser.add_argument("--ticker", type=str, default=None,
                        help="Single ticker symbol to fetch")
    parser.add_argument("--news-tier", choices=["tier1"], default=None,
                        help="Filter news to Tier-1 financial press (default: unfiltered)")
    parser.add_argument("--period", type=str, default="6mo",
                        help="Price-history range, e.g. 6mo, 1y, 3y (default: 6mo)")
    args = parser.parse_args()

    if args.ticker:
        main_single_ticker(args.ticker.upper(), news_tier=args.news_tier,
                           period=args.period)
    elif args.input_path:
        main(args.input_path, news_tier=args.news_tier, period=args.period)
    else:
        parser.print_help()
        sys.exit(1)
