import json
import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _ai_capital_store as store
import build_x_analyst_digest as bx
import scrape_x_analysts as sx
from _rag_fakes import FakeClient

DAY = date(2026, 10, 19)


def _tweet(tid, user="outliercapx", text="Vertiv CDU backlog up again $VRT", quoted=None):
    return {"id": tid, "username": user, "name": user, "text": text,
            "created_at": "2026-10-19T14:05:00.000000Z", "url": f"https://x.com/{user}/status/{tid}",
            "likes": 1, "retweets": 0, "replies": 0, "views": 0, "engagement_score": 1, "images": [],
            "conversation_id": tid, "is_reply": False, "in_reply_to_status_id": "",
            "in_reply_to_screen_name": "", "quoted": quoted}


def _seed(root, tweets):
    store._write_json(sx.tweets_dir(root) / f"{DAY.isoformat()}.json",
                      {"date": DAY.isoformat(), "handles": {}, "tweets": tweets})


def _digest(refs=("x:1",), extra_ref=None):
    takes = [{"analyst": "outliercapx", "text": "CDU demand strong.", "tickers": ["VRT"], "stance": "bullish",
              "layer": 2, "refs": list(refs) + ([extra_ref] if extra_ref else [])}]
    return json.dumps({"day_summary": "Cooling came up.", "cooling_takes": takes, "supply_chain_takes": [],
                       "other_topics": [{"topic": "Macro", "text": "Rates.", "analysts": ["alc2022"], "refs": ["x:2"]}]})


def test_template_has_placeholders_and_posts_last():
    prompt, schema, version = bx.load_template()
    for ph in ("{{DATE}}", "{{LAYERS}}", "{{TICKERS}}", "{{SC_LAYERS}}", "{{SC_TICKERS}}", "{{ANALYSTS}}",
               "{{SCHEMA}}", "{{POSTS}}"):
        assert ph in prompt
    assert prompt.index("{{POSTS}}") > prompt.index("{{SCHEMA}}") and len(version) == 12


def test_prompt_contains_refs_and_quoted_text():
    q = {"id": "9", "username": "other", "text": "quoted {{SCHEMA}} stays", "url": ""}
    tweets = [_tweet("1"), _tweet("2", "alc2022", "rates", quoted=q)]
    prompt, schema, _ = bx.load_template()
    out = bx.build_prompt(prompt, schema, DAY, tweets, bx.outlook._universe())
    assert "[x:1] @outliercapx 14:05 UTC" in out and "[x:2] @alc2022" in out
    assert "> @other: quoted {{SCHEMA}} stays" in out and "alc2022, outliercapx" in out
    assert "- SIVE.ST (Sivers) — layer 1" in out and "Photonics-SOI" in out and "{{SC_" not in out


def test_ok_build_drops_unknown_refs_and_uses_requested_model(tmp_path):
    _seed(tmp_path, [_tweet("1"), _tweet("2", "alc2022", "rates")])
    client = FakeClient([_digest(extra_ref="x:999")])
    env = bx.build_day(DAY, tmp_path, client=client, model="claude-sonnet-5-5")
    assert env["status"] == "ok" and env["model"] == "claude-sonnet-5-5"
    assert client.calls[0]["model"] == "claude-sonnet-5-5"
    assert env["digest"]["cooling_takes"][0]["refs"] == ["x:1"]
    assert any("x:999" in w for w in env["warnings"])
    assert env["evidence"]["x:1"]["url"] == "https://x.com/outliercapx/status/1"
    assert bx.load_digest(DAY, tmp_path)["status"] == "ok"


def test_empty_day_makes_no_call(tmp_path):
    _seed(tmp_path, [])
    client = FakeClient([])
    env = bx.build_day(DAY, tmp_path, client=client)
    assert env["status"] == "empty" and client.calls == []


def test_unchanged_day_skipped_force_rebuilds(tmp_path):
    _seed(tmp_path, [_tweet("1"), _tweet("2", "alc2022")])
    bx.build_day(DAY, tmp_path, client=FakeClient([_digest()]))
    client = FakeClient([])
    assert bx.build_day(DAY, tmp_path, client=client)["status"] == "ok" and client.calls == []
    client = FakeClient([_digest()])
    bx.build_day(DAY, tmp_path, client=client, force=True)
    assert len(client.calls) == 1


def test_new_tweet_triggers_rebuild(tmp_path):
    _seed(tmp_path, [_tweet("1"), _tweet("2", "alc2022")])
    bx.build_day(DAY, tmp_path, client=FakeClient([_digest()]))
    _seed(tmp_path, [_tweet("1"), _tweet("2", "alc2022"), _tweet("3")])
    assert bx.needs_build(DAY, tmp_path)[2] == "build"


def test_missing_key_is_pending(tmp_path, monkeypatch):
    _seed(tmp_path, [_tweet("1")])
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(bx.synth, "_load_env", lambda: None)
    env = bx.build_day(DAY, tmp_path)
    assert env["status"] == "pending" and "ANTHROPIC_API_KEY" in env["error"]


def test_list_digests_newest_first(tmp_path):
    for d in ("2026-10-17", "2026-10-19", "2026-10-18"):
        store._write_json(bx.digests_dir(tmp_path) / f"{d}.json", {"date": d, "status": "empty"})
    assert [e["date"] for e, _ in bx.list_digests(tmp_path)] == ["2026-10-19", "2026-10-18", "2026-10-17"]


def test_cli_requires_yes_for_many_days(monkeypatch, capsys):
    monkeypatch.setattr(bx, "needs_build", lambda d, root=None, force=False: (True, [_tweet("1")], "build"))
    monkeypatch.setattr(bx, "build_day", lambda *a, **k: pytest.fail("must not build"))
    assert bx.main(["--since", "2026-10-01", "--until", "2026-10-05"]) == 2
    assert "--yes" in capsys.readouterr().out


def test_list_digests_includes_scraped_days_without_digest(tmp_path):
    _seed(tmp_path, [_tweet("1")])
    store._write_json(bx.digests_dir(tmp_path) / "2026-10-18.json", {"date": "2026-10-18", "status": "empty"})
    rows = bx.list_digests(tmp_path)
    assert [e["date"] for e, _ in rows] == ["2026-10-19", "2026-10-18"]
    assert rows[0][0]["status"] == "pending" and "not digested" in rows[0][0]["error"]
    assert rows[0][1]["tweets"][0]["id"] == "1"
