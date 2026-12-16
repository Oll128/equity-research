import json
import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import fetch_cooling_news as fcn


def _art(title, source="Reuters", desc="", day="2026-12-01"):
    return {"title": title, "description": desc, "source": {"name": source}, "url": f"https://x/{title}",
            "publishedAt": f"{day}T10:00:00Z"}


def test_rank_requires_alias_drops_junk_dupes_and_orders_by_tier_then_date():
    arts = [_art("Vertiv raises guidance", "Biztoc.com", day="2026-12-08"),
            _art("Vertiv raises guidance", "Biztoc.com"),                 # duplicate title
            _art("Vertiv wins CDU order", "Reuters", day="2026-12-01"),
            _art("Markets wrap", "Reuters", desc="no company here"),        # alias missing
            _art("Vertiv outlet tester $4.99", "Dealcatcher.com"),          # junk publisher
            _art("[Removed]")]
    out = fcn.rank(arts, ["vertiv"])
    assert [n["title"] for n in out] == ["Vertiv wins CDU order", "Vertiv raises guidance"]
    assert out[0] == {"title": "Vertiv wins CDU order", "link": "https://x/Vertiv wins CDU order",
                      "publisher": "Reuters", "published": "2026-12-01"}


def test_main_records_errors_without_aborting(tmp_path):
    def get(url):
        if "Vertiv" in url:
            raise OSError("boom")
        return {"status": "ok", "articles": [_art("AAON backlog grows", "Reuters")]}
    path = fcn.main(date(2026, 12, 9), tmp_dir=tmp_path, api_key="k", get=get)
    d = json.loads(open(path).read())
    assert "VRT" in d["errors"] and d["tickers"]["VRT"] == []
    assert d["tickers"]["AAON"][0]["title"] == "AAON backlog grows"


def test_main_without_key_writes_error_file(tmp_path, monkeypatch):
    monkeypatch.delenv("NEWSAPI_KEY", raising=False)
    monkeypatch.setattr(fcn, "load_key", lambda: None)
    d = json.loads(open(fcn.main(date(2026, 12, 9), tmp_dir=tmp_path)).read())
    assert d["errors"] == {"*": "NEWSAPI_KEY not set"} and d["tickers"] == {}
