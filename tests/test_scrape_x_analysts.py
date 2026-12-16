import json
import os
import sys
from datetime import date
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import scrape_x_analysts as sx


def raw(tid, sn="outliercapx", created="2026-10-19T12:00:00.000000Z", text="VRT CDU orders look strong",
        likes=1, quoted=None, reply_to=None):
    t = {"id_str": tid, "user": {"screen_name": sn, "name": sn.title()}, "full_text": text,
         "tweet_created_at": created, "favorite_count": likes, "retweet_count": 0, "reply_count": 0,
         "views_count": 10, "conversation_id_str": tid}
    if quoted:
        t["quoted_status"] = quoted
    if reply_to:
        t["in_reply_to_status_id_str"] = reply_to
        t["in_reply_to_screen_name"] = sn
    return t


class FakeHTTP:
    def __init__(self, pages_by_handle, fail=()):
        self.pages = pages_by_handle
        self.fail = set(fail)
        self.calls = []

    def get(self, url, headers=None, params=None, timeout=None):
        q = params["query"]
        self.calls.append(dict(params))
        handle = q.split()[0][len("from:"):]
        if handle in self.fail:
            return SimpleNamespace(status_code=402, text="no credits", json=lambda: {})
        pages = self.pages.get(handle, [[]])
        idx = int(params.get("cursor", 0))
        page = pages[idx] if idx < len(pages) else []
        nxt = str(idx + 1) if idx + 1 < len(pages) else None
        return SimpleNamespace(status_code=200, text="", json=lambda: {"tweets": page, "next_cursor": nxt})


def test_normalize_keeps_id_reply_and_quote():
    q = {"id_str": "9", "user": {"screen_name": "other"}, "full_text": "quoted text"}
    t = sx.normalize(raw("1", quoted=q, reply_to="5"))
    assert t["id"] == "1" and t["url"] == "https://x.com/outliercapx/status/1"
    assert t["is_reply"] and t["in_reply_to_status_id"] == "5"
    assert t["quoted"] == {"id": "9", "username": "other", "text": "quoted text",
                           "url": "https://x.com/other/status/9"}


def test_chunk_windows_cover_range_inclusively():
    w = sx.chunk_windows(date(2026, 9, 20), date(2026, 10, 19))
    assert w[0][0] == date(2026, 9, 20) and w[-1][1] == date(2026, 10, 19)
    assert len(w) == 5 and all((e - s).days <= 6 for s, e in w)
    assert sx.build_query("x", date(2026, 10, 19), date(2026, 10, 19)).endswith("until:2026-10-20")


def test_utc_day_bucketing_edges(tmp_path):
    http = FakeHTTP({"a": [[raw("1", "a", "2026-10-18T23:59:59.000000Z"),
                            raw("2", "a", "2026-10-19T00:00:00.000000Z")]]})
    sx.scrape(["a"], date(2026, 10, 18), date(2026, 10, 19), "k", root=tmp_path, http=http, log=lambda *_: None)
    d18 = sx.load_day(date(2026, 10, 18), tmp_path)
    d19 = sx.load_day(date(2026, 10, 19), tmp_path)
    assert [t["id"] for t in d18["tweets"]] == ["1"]
    assert [t["id"] for t in d19["tweets"]] == ["2"]


def test_merge_dedupes_and_keeps_newest_metrics(tmp_path):
    d = date(2026, 10, 19)
    sx.scrape(["a"], d, d, "k", root=tmp_path, http=FakeHTTP({"a": [[raw("1", "a", likes=1)]]}), log=lambda *_: None)
    sx.scrape(["a"], d, d, "k", root=tmp_path, http=FakeHTTP({"a": [[raw("1", "a", likes=50)]]}), log=lambda *_: None)
    day = sx.load_day(d, tmp_path)
    assert len(day["tweets"]) == 1 and day["tweets"][0]["likes"] == 50


def test_failed_handle_recorded_others_continue(tmp_path):
    d = date(2026, 10, 19)
    http = FakeHTTP({"a": [[raw("1", "a")]]}, fail={"b"})
    sx.scrape(["a", "b"], d, d, "k", root=tmp_path, http=http, log=lambda *_: None)
    day = sx.load_day(d, tmp_path)
    assert day["handles"]["a"]["fetch_success"] is True
    assert day["handles"]["b"]["fetch_success"] is False and "402" in day["handles"]["b"]["error"]
    assert [t["id"] for t in day["tweets"]] == ["1"]


def test_pagination_and_page_cap_flag(tmp_path):
    d = date(2026, 10, 19)
    http = FakeHTTP({"a": [[raw("1", "a")], [raw("2", "a")], [raw("3", "a")]]})
    sx.scrape(["a"], d, d, "k", root=tmp_path, http=http, max_pages=2, log=lambda *_: None)
    day = sx.load_day(d, tmp_path)
    assert len(day["tweets"]) == 2 and "page cap" in day["handles"]["a"]["error"]


def test_missing_key_degrades(tmp_path):
    d = date(2026, 10, 19)
    http = FakeHTTP({})
    sx.scrape(["a"], d, d, "", root=tmp_path, http=http, log=lambda *_: None)
    assert http.calls == []
    assert sx.load_day(d, tmp_path)["handles"]["a"]["error"] == "SOCIALDATA_API_KEY missing"


def test_handles_from_universe():
    hs = sx.load_handles()
    assert "aleabitoreddit" in hs and len(hs) == 5


def test_dry_run_makes_no_calls(capsys, monkeypatch):
    monkeypatch.setattr(sx.requests, "get", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network")))
    assert sx.main(["--since", "2026-10-01", "--until", "2026-10-14", "--handles", "a,b", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert out.count("from:") == 4 and "No API calls" in out
