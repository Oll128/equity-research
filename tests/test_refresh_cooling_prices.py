import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import refresh_cooling_prices as rcp  # noqa: E402

BASE = {"date": "2026-12-14", "rivals": {"X": {"r": 1}}, "stocks": {
    "VRT": {"ticker": "VRT", "fetch_success": True, "financials": {"current_price": 100},
            "price_history": {"close": [99, 100]}, "fundamentals": {"roic": 0.3}, "debt_ladder": {"a": 1},
            "next_earnings": "2027-02-10"},
    "AAON": {"ticker": "AAON", "fetch_success": True, "financials": {"current_price": 50},
             "price_history": {"close": [50]}, "fundamentals": {"roic": 0.2}}}}


def fake_fetch(sym):
    if sym == "AAON":
        raise RuntimeError("timeout")
    return {"ticker": sym, "fetch_success": True, "financials": {"current_price": 120},
            "price_history": {"close": [100, 120]}, "news": []}


def test_refresh_replaces_prices_and_keeps_slow_data():
    now = datetime(2026, 12, 16, 9, tzinfo=timezone.utc)
    new, ok, failed = rcp.refresh(BASE, ["VRT", "AAON"], fake_fetch, date(2026, 12, 16), now)
    vrt = new["stocks"]["VRT"]
    assert ok == ["VRT"] and failed == ["AAON"]
    assert vrt["financials"]["current_price"] == 120 and vrt["price_history"]["close"][-1] == 120
    assert vrt["fundamentals"] == {"roic": 0.3} and vrt["debt_ladder"] == {"a": 1}
    assert vrt["next_earnings"] == "2027-02-10"
    assert new["stocks"]["AAON"]["financials"]["current_price"] == 50
    assert "timeout" in new["stocks"]["AAON"]["prices_stale"]
    assert new["date"] == "2026-12-16" and new["base_date"] == "2026-12-14" and new["price_refresh"]
    assert new["rivals"] == BASE["rivals"]
    assert BASE["stocks"]["VRT"]["financials"]["current_price"] == 100  # input not mutated


def _write(tmp, d, obj):
    (tmp / f"ai_capital_stock_data_{d}.json").write_text(json.dumps(obj))


def test_main_builds_on_latest_file_renders_and_copies(tmp_path):
    _write(tmp_path, "2026-12-09", dict(BASE, date="2026-12-09"))
    _write(tmp_path, "2026-12-14", BASE)
    _write(tmp_path, "2026-12-20", {"date": "future"})  # after the run date: ignored
    (tmp_path / "ai_capital_stock_data_2026-12-15.json").write_text("{broken")  # unreadable: skipped

    def render(d):
        p = tmp_path / f"cooling_portfolio_{d.isoformat()}.html"
        p.write_text("page")
        return str(p)
    rc = rcp.main(["--date", "2026-12-16"], fetch=lambda s: fake_fetch("VRT"), tmp_dir=tmp_path, render=render,
                  publish_repo=tmp_path / "no-repo")
    out = json.loads((tmp_path / "ai_capital_stock_data_2026-12-16.json").read_text())
    assert rc == 0 and out["base_date"] == "2026-12-14"
    assert (tmp_path / "cooling_portfolio_latest.html").read_text() == "page"


def test_main_writes_nothing_when_every_fetch_fails(tmp_path):
    _write(tmp_path, "2026-12-14", BASE)
    rc = rcp.main(["--date", "2026-12-16", "--no-render"], fetch=lambda s: {"fetch_success": False}, retry_wait=0,
                  tmp_dir=tmp_path)
    assert rc == 1 and not (tmp_path / "ai_capital_stock_data_2026-12-16.json").exists()


def test_main_without_any_stock_file(tmp_path):
    assert rcp.main(["--date", "2026-12-16", "--no-render"], fetch=fake_fetch, tmp_dir=tmp_path) == 1


def test_prune_removes_only_old_daily_files(tmp_path):
    _write(tmp_path, "2026-11-20", {"price_refresh": True})   # old daily: removed
    _write(tmp_path, "2026-11-23", {"date": "2026-11-23"})    # old weekly: kept
    _write(tmp_path, "2026-12-10", {"price_refresh": True})   # recent daily: kept
    removed = rcp.prune(tmp_path, date(2026, 12, 16))
    assert removed == ["ai_capital_stock_data_2026-11-20.json"]
    assert sorted(p.name for p in Path(tmp_path).glob("*.json")) == [
        "ai_capital_stock_data_2026-11-23.json", "ai_capital_stock_data_2026-12-10.json"]


def test_same_day_rewrite_of_weekly_file_stays_a_weekly_file():
    new, _, _ = rcp.refresh(BASE, ["VRT"], fake_fetch, date(2026, 12, 14))
    assert new["price_refresh"] is False
    daily = dict(BASE, date="2026-12-15", price_refresh=True)
    assert rcp.refresh(daily, ["VRT"], fake_fetch, date(2026, 12, 15))[0]["price_refresh"] is True


def _git(*a, cwd):
    import subprocess
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)


def test_publish_copies_commits_and_pushes(tmp_path):
    remote, repo = tmp_path / "remote.git", tmp_path / "repo"
    _git("init", "--bare", "-q", str(remote), cwd=tmp_path)
    _git("init", "-q", "-b", "main", str(repo), cwd=tmp_path)
    for k, v in (("user.name", "test"), ("user.email", "test@example.com")):
        _git("config", k, v, cwd=repo)
    _git("remote", "add", "origin", str(remote), cwd=repo)
    (repo / "README.md").write_text("x")
    _git("add", ".", cwd=repo); _git("commit", "-qm", "init", cwd=repo); _git("push", "-q", "-u", "origin", "main", cwd=repo)
    page = tmp_path / "page.html"
    page.write_text("<html>v1</html>")
    assert rcp.publish(page, repo, date(2026, 12, 16)) == "publish: pushed docs/index.html"
    assert (repo / "docs" / "index.html").read_text() == "<html>v1</html>"
    assert "unchanged" in rcp.publish(page, repo, date(2026, 12, 16))
    # a commit left unpushed by an earlier failed run is pushed on the next run
    (repo / "extra.txt").write_text("y")
    _git("add", ".", cwd=repo); _git("commit", "-qm", "local only", cwd=repo)
    assert rcp.publish(page, repo, date(2026, 12, 17)) == "publish: pushed docs/index.html"
    import subprocess
    assert subprocess.run(["git", "rev-list", "--count", "@{u}..HEAD"], cwd=repo, capture_output=True,
                          text=True).stdout.strip() == "0"


def test_publish_skips_without_repo_and_reports_push_failure(tmp_path):
    assert "skipped" in rcp.publish(tmp_path / "p.html", tmp_path / "nothing", date(2026, 12, 16))
    repo = tmp_path / "repo"
    _git("init", "-q", str(repo), cwd=tmp_path)
    for k, v in (("user.name", "test"), ("user.email", "test@example.com")):
        _git("config", k, v, cwd=repo)
    page = tmp_path / "p.html"
    page.write_text("x")
    assert "push failed" in rcp.publish(page, repo, date(2026, 12, 16))  # no remote configured


def test_main_retries_once_when_every_fetch_fails(tmp_path, monkeypatch):
    _write(tmp_path, "2026-12-14", BASE)
    state = {"network_up": False, "waits": []}

    def wait(s):  # the network comes up while we wait
        state["waits"].append(s)
        state["network_up"] = True

    def fetch(sym):
        return fake_fetch("VRT") if state["network_up"] else {"fetch_success": False}

    monkeypatch.setattr(rcp.time, "sleep", wait)
    rc = rcp.main(["--date", "2026-12-16", "--no-render"], fetch=fetch, tmp_dir=tmp_path, retry_wait=5)
    assert rc == 0 and state["waits"] == [5]
    assert (tmp_path / "ai_capital_stock_data_2026-12-16.json").exists()
