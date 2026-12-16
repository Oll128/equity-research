import json
import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import fetch_ai_capital_data as ingest

UNIVERSE = {"tickers": [{"ticker": "VRT", "layer": 2}, {"ticker": "AAON", "layer": 3}],
            "ingest": {"accounts": [], "keywords": []}}


def ok_fetch(symbol, news_tier=None, period="6mo"):
    return {"ticker": symbol, "fetch_success": True, "error": None,
            "price_history": {"dates": ["2026-09-30"], "close": [1.0], "volume": [1]},
            "financials": {"current_price": 1.0}, "news": []}


def test_fetch_stocks_degrades_per_ticker():
    def fetch(symbol, news_tier=None, period="6mo"):
        if symbol == "AAON":
            raise RuntimeError("boom")
        return ok_fetch(symbol)
    stocks = ingest.fetch_stocks(UNIVERSE, fetch=fetch, earnings=None, fundamentals=None, debt_ladder=None)
    assert stocks["VRT"]["fetch_success"] is True
    assert stocks["AAON"] == {"ticker": "AAON", "fetch_success": False, "error": "boom"}


def test_empty_ingest_calls_no_scraper():
    def explode(*a, **k):
        raise AssertionError("scraper should not be called")
    feed = ingest.fetch_feed(UNIVERSE, date(2026, 10, 1), user_scraper=explode, keyword_scraper=explode)
    assert feed["items"] == [] and feed["fetch_success"] is True and feed["error"] is None


def test_feed_merges_sources_sorted_and_records_failures(tmp_path):
    universe = {"tickers": [], "ingest": {"accounts": ["good", "broken"], "keywords": ["Vertiv CDU"]}}

    def user_scraper(handle):
        if handle == "broken":
            raise SystemExit(1)
        path = tmp_path / f"u_{handle}.json"
        path.write_text(json.dumps({"tweets": [{"text": "u", "username": handle, "created_at": "c",
                                                "url": "https://x.com/u", "engagement_score": 5}]}))
        return str(path)

    def keyword_scraper(keywords, since, until, top_n, slug, out_path):
        assert since == "2026-09-24" and until == "2026-10-02"
        with open(out_path, "w") as f:
            json.dump({"tweets": [{"text": "k", "username": "z", "created_at": "c",
                                   "url": "https://x.com/k", "engagement_score": 9}]}, f)

    feed = ingest.fetch_feed(universe, date(2026, 10, 1), user_scraper=user_scraper,
                             keyword_scraper=keyword_scraper, tmp_dir=tmp_path)
    assert [i["text"] for i in feed["items"]] == ["k", "u"]
    assert feed["items"][0]["via"] == '"Vertiv CDU"' and feed["items"][1]["via"] == "@good"
    assert feed["fetch_success"] is False and "@broken" in feed["error"]


def test_main_writes_both_files(tmp_path):
    upath = tmp_path / "u.json"
    upath.write_text(json.dumps(UNIVERSE))
    stock_path, feed_path = ingest.main(date(2026, 10, 1), tmp_dir=tmp_path, universe_path=upath, fetch=ok_fetch, earnings=None,
                                       fundamentals=lambda s: {"fetch_success": True, "symbol": s},
                                       debt_ladder=lambda s: {"fetch_success": False, "error": "offline"})
    assert stock_path.endswith("ai_capital_stock_data_2026-10-01.json")
    assert feed_path.endswith("ai_capital_feed_2026-10-01.json")
    data = json.loads(open(stock_path).read())
    assert data["date"] == "2026-10-01" and set(data["stocks"]) == {"VRT", "AAON"}


def test_fetch_stocks_attaches_fundamentals_per_ticker():
    stocks = ingest.fetch_stocks(UNIVERSE, fetch=ok_fetch, earnings=None,
                                 fundamentals=lambda s: {"fetch_success": s == "VRT"}, debt_ladder=None)
    assert stocks["VRT"]["fundamentals"] == {"fetch_success": True}
    assert stocks["AAON"]["fundamentals"] == {"fetch_success": False}


def test_debt_ladder_fetched_for_sec_filers_only():
    universe = {"tickers": [{"ticker": "VRT", "layer": 2},
                            {"ticker": "AAON", "layer": 3, "sec_filer": True},
                            {"ticker": "ZZNF.PA", "layer": 2, "sec_filer": False}],
                "supply_chain": {"tickers": [{"ticker": "NVDA", "layer": 3, "sec_filer": True}]}}
    asked = []
    stocks = ingest.fetch_stocks(universe, fetch=ok_fetch, earnings=None, fundamentals=None,
                                 debt_ladder=lambda s: asked.append(s) or {"fetch_success": True})
    assert asked == ["AAON"]  # flag-driven, cooling only
    assert all("debt_ladder" not in stocks[t] for t in ("VRT", "ZZNF.PA", "NVDA"))


def test_fundamentals_with_sec_skips_suffixed_listings_and_overlays_us():
    calls = []
    yahoo = lambda s: {"fetch_success": True, "annual": {}, "ttm": {}, "quarterly": {}}
    def sec(s):
        calls.append(s)
        return {"fetch_success": True, "cik": 1, "annual": {"NetIncome": [["2025-12-31", 5]]}, "ttm": {}, "quarterly": {}}
    assert "sources" not in ingest.fundamentals_with_sec("SU.PA", yahoo, sec) and calls == []
    out = ingest.fundamentals_with_sec("VRT", yahoo, sec)
    assert calls == ["VRT"] and out["sources"]["statements"]["annual:NetIncome"] == "SEC"
