"""
Daily price refresh of the AI Data-Centre Cooling dashboard (free: Yahoo only, no paid calls).

Takes the newest full stock file (.tmp/ai_capital_stock_data_<DATE>.json, written by the weekly run), re-fetches
price history and quote for the cooling names only, keeps everything slower-moving (fundamentals, SEC overlay, debt
ladder, next earnings, rivals) from that file, writes today's stock file and re-renders the page:

    .tmp/cooling_portfolio_<TODAY>.html   and   .tmp/cooling_portfolio_latest.html (fixed link)

Last price, 1D, 1M, 3M, 6M and vs-200D all derive from the refreshed price history.
A name whose fetch fails keeps its previous prices (marked stale); if every fetch fails nothing is written.
Daily price-only files older than KEEP_DAYS are pruned; full weekly files are never touched.

Scheduled by ~/Library/LaunchAgents/com.stockanalysis.cooling-prices.plist (daily 09:00; launchd runs a missed slot
when the Mac wakes, not if it was switched off). Must run in the ai-capital conda env.

Publishing: if the equity-research repo exists at PUBLISH_REPO (override with env COOLING_PUBLISH_REPO), the page is
copied to its docs/index.html and committed + pushed (GitHub Pages serves it). A failed push is reported, never fatal.

Usage:
    python tools/refresh_cooling_prices.py [--date YYYY-MM-DD] [--no-render] [--no-publish]
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parent.parent
TMP = ROOT / ".tmp"
UNIVERSE = ROOT / "tools" / "ai_capital_universe.json"
KEEP_DAYS = 14
PUBLISH_REPO = Path(os.environ.get("COOLING_PUBLISH_REPO") or Path.home() / "equity-research")
PRICE_KEYS = ("financials", "price_history", "news")  # what a quote fetch replaces; the rest is carried over


def _date_of(path):
    try:
        return datetime.strptime(path.stem.rsplit("_", 1)[-1], "%Y-%m-%d").date()
    except ValueError:
        return None


def latest_stock_file(tmp_dir, on_or_before):
    """Newest readable stock file dated on or before `on_or_before`, or None."""
    files = sorted((p for p in tmp_dir.glob("ai_capital_stock_data_*.json")
                    if (_date_of(p) or date.max) <= on_or_before), key=_date_of, reverse=True)
    for p in files:
        try:
            return p, json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
    return None


def refresh(stock_file, tickers, fetch, run_date, now=None):
    """Return (new stock file, refreshed tickers, failed tickers). The input is not mutated."""
    out = json.loads(json.dumps(stock_file))
    stocks = out.setdefault("stocks", {})
    ok, failed = [], []
    for sym in tickers:
        try:
            fresh = fetch(sym)
        except Exception as exc:  # noqa: BLE001 - a failed name degrades, it does not abort
            fresh = {"fetch_success": False, "error": str(exc)}
        prev = stocks.get(sym) or {"ticker": sym}
        if fresh.get("fetch_success"):
            prev.update({k: fresh[k] for k in PRICE_KEYS if k in fresh})
            prev["fetch_success"] = True
            prev.pop("prices_stale", None)
            ok.append(sym)
        else:
            prev["prices_stale"] = fresh.get("error") or "fetch failed"
            failed.append(sym)
        stocks[sym] = prev
    same_day = stock_file.get("date") == run_date.isoformat()
    out["base_date"] = stock_file.get("base_date") or stock_file.get("date")
    out["date"] = run_date.isoformat()
    # A same-day rewrite of the weekly run's full file (Mondays) keeps its status, so prune never deletes it.
    out["price_refresh"] = bool(stock_file.get("price_refresh")) if same_day else True
    out["prices_refreshed_at"] = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    return out, ok, failed


def prune(tmp_dir, today, keep_days=KEEP_DAYS):
    """Delete daily price-only stock files older than keep_days; full weekly files are kept."""
    removed = []
    for p in tmp_dir.glob("ai_capital_stock_data_*.json"):
        d = _date_of(p)
        if not d or (today - d).days <= keep_days:
            continue
        try:
            if json.loads(p.read_text(encoding="utf-8")).get("price_refresh"):
                p.unlink()
                removed.append(p.name)
        except (OSError, json.JSONDecodeError):
            continue
    return removed


def publish(page, repo, run_date, git=None):
    """Copy the page to <repo>/docs/index.html, commit and push. Returns a one-line status; never raises."""
    repo = Path(repo)
    if not (repo / ".git").exists():
        return f"publish skipped: no git repo at {repo}"
    # .env's GH_TOKEN (loaded by other tools into this process) is stale; drop it so git's gh credential helper
    # falls back to the keyring login.
    env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
    git = git or (lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True,
                                            timeout=120, env=env))
    target = repo / "docs" / "index.html"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(page, target)
    git("add", "docs/index.html")
    if git("diff", "--cached", "--quiet").returncode == 0:
        ahead = git("rev-list", "--count", "@{u}..HEAD")
        if ahead.returncode != 0 or ahead.stdout.strip() in ("", "0"):
            return "publish: page unchanged, nothing to push"
        # an earlier run committed but failed to push: retry it now
    else:
        done = git("commit", "-m", f"Daily price refresh {run_date.isoformat()}")
        if done.returncode != 0:
            return f"publish failed at commit: {(done.stderr or done.stdout).strip()[:200]}"
    pushed = git("push", "--quiet")
    if pushed.returncode != 0:
        return f"publish committed but push failed (retried next run): {pushed.stderr.strip()[:200]}"
    return "publish: pushed docs/index.html"


def main(argv=None, fetch=None, tmp_dir=TMP, render=None, publish_repo=None, retry_wait=180):
    ap = argparse.ArgumentParser(description="Daily price refresh of the cooling dashboard.")
    ap.add_argument("--date", help="Run date YYYY-MM-DD (default: today)")
    ap.add_argument("--no-render", action="store_true", help="Write the stock file only")
    ap.add_argument("--no-publish", action="store_true", help="Don't copy the page into the equity-research repo")
    args = ap.parse_args(argv)
    run_date = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else date.today()
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    print(f"[{stamp}] cooling price refresh for {run_date}")

    base = latest_stock_file(tmp_dir, run_date)
    if not base:
        print("  No stock file to build on; run tools/run_cooling_weekly.py first.", file=sys.stderr)
        return 1
    base_path, base_file = base
    universe = json.loads(UNIVERSE.read_text(encoding="utf-8"))
    tickers = [t["ticker"] for t in universe["tickers"]]
    if fetch is None:
        import fetch_stock_data
        fetch = lambda s: fetch_stock_data.fetch_ticker_data(s, news_tier="tier1", period="1y")  # noqa: E731

    new, ok, failed = refresh(base_file, tickers, fetch, run_date)
    if not ok and retry_wait:
        # launchd fires on wake, often before the network is up (DNS errors): wait once and retry
        print(f"  Every price fetch failed; retrying in {retry_wait}s")
        time.sleep(retry_wait)
        new, ok, failed = refresh(base_file, tickers, fetch, run_date)
    print(f"  Base: {base_path.name} · refreshed {len(ok)}/{len(tickers)}"
          + (f" · kept old prices for {', '.join(failed)}" if failed else ""))
    if not ok:
        print("  Every price fetch failed; nothing written.", file=sys.stderr)
        return 1
    out_path = tmp_dir / f"ai_capital_stock_data_{run_date.isoformat()}.json"
    if out_path.exists() and out_path != base_path:
        print(f"  Overwriting {out_path.name}")
    out_path.write_text(json.dumps(new, indent=2, ensure_ascii=False), encoding="utf-8")

    if not args.no_render:
        if render is None:
            import generate_ai_capital_dashboard as gen
            render = lambda d: gen.main(d, public=True)  # noqa: E731
        page = Path(render(run_date))
        shutil.copyfile(page, tmp_dir / "cooling_portfolio_latest.html")
        print(f"  Page: {page.name} → cooling_portfolio_latest.html")
        if not args.no_publish:
            print("  " + publish(page, publish_repo or PUBLISH_REPO, run_date))

    removed = prune(tmp_dir, run_date)
    if removed:
        print(f"  Pruned {len(removed)} old daily file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
