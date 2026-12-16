"""
Weekly refresh of the AI Data-Centre Cooling dashboard (and the AI Physical Capital dashboard it shares data with).

Steps, halting only if the stock fetch fails (everything later degrades):
1. fetch_ai_capital_data.py   free: prices, financials, SEC overlay, rivals
2. fetch_cooling_news.py      free: NewsAPI cooling headlines (a failure is logged, not fatal)
3. build_cooling_outlook.py   PAID, monthly: one Opus call (~$0.30-0.50). Runs only when the last successful
                              outlook is at least REBUILD_DAYS old (user's choice 2026-12-09: free weekly, paid
                              monthly). --rebuild always|never overrides.
4. snapshot                   writes data/ai_capital/snapshots/cooling_<DATE>.json for the rolling-quarter comparison
5. generate both dashboards   .tmp/cooling_portfolio_<DATE>.html and .tmp/ai_capital_dashboard_<DATE>.html

Scheduled by ~/Library/LaunchAgents/com.stockanalysis.cooling-weekly.plist (Mondays 07:00; launchd runs a missed
slot when the Mac wakes, not if it was switched off). Must run in the ai-capital conda env.

Usage:
    python tools/run_cooling_weekly.py [--date YYYY-MM-DD] [--rebuild auto|always|never] [--dry-run]
    python tools/run_cooling_weekly.py --backfill   # free, one-off: snapshots from older .tmp stock files
"""

import argparse
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _ai_capital_store as store  # noqa: E402
import _cooling_snapshots as snap  # noqa: E402
import build_cooling_outlook as outlook  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
REBUILD_DAYS = 28


def outlook_age_days(env, today):
    """Days since the last successful outlook build, or None if there is none."""
    if not env or env.get("status") != "ok" or not env.get("built_at"):
        return None
    built = datetime.fromisoformat(env["built_at"]).astimezone(timezone.utc).date()
    return (today - built).days


def should_rebuild(mode, env, today, days=REBUILD_DAYS):
    if mode in ("always", "never"):
        return mode == "always"
    age = outlook_age_days(env, today)
    return age is None or age >= days


def backfill(tmp_dir=ROOT / ".tmp", root=store.DATA_ROOT):
    """Snapshots from older .tmp/ai_capital_stock_data_<DATE>.json files that have none yet. Prices and company
    metrics only: past outlooks are not reconstructed (no figures or confidence for those dates)."""
    import json
    universe = json.loads((ROOT / "tools" / "ai_capital_universe.json").read_text(encoding="utf-8"))
    have = {s["date"] for s in snap.load_snapshots(root)}
    made = []
    for f in sorted(Path(tmp_dir).glob("ai_capital_stock_data_*.json")):
        d = f.stem.rsplit("_", 1)[-1]
        if d in have or d >= date.today().isoformat():  # today's snapshot comes from the weekly run, with the outlook
            continue
        stocks = json.loads(f.read_text(encoding="utf-8")).get("stocks") or {}
        made.append(snap.save_snapshot(snap.build_snapshot(universe, stocks, None, date.fromisoformat(d)), root))
    return made


def _run(args, log):
    print(f"$ {' '.join(args)}", flush=True)
    res = subprocess.run([sys.executable] + args, cwd=ROOT)
    log.append((" ".join(args), res.returncode))
    return res.returncode


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    p.add_argument("--date", help="Run date YYYY-MM-DD (default: today)")
    p.add_argument("--rebuild", choices=("auto", "always", "never"), default="auto",
                   help=f"Paid outlook rebuild: auto = only if the last build is {REBUILD_DAYS}+ days old")
    p.add_argument("--dry-run", action="store_true", help="Say what would run; run nothing")
    p.add_argument("--backfill", action="store_true", help="Free: snapshot older .tmp stock files, then exit")
    a = p.parse_args(argv)
    if a.backfill:
        for path in backfill():
            print(f"Snapshot: {path}")
        return 0
    run_date = date.fromisoformat(a.date) if a.date else date.today()
    ds = ["--date", run_date.isoformat()]
    env = outlook.load_latest()
    rebuild = should_rebuild(a.rebuild, env, run_date)
    age = outlook_age_days(env, run_date)
    print(f"Cooling weekly refresh {run_date} · outlook age {age if age is not None else 'none'} days · "
          f"paid rebuild: {'YES' if rebuild else 'no'}")
    if a.dry_run:
        return 0
    log = []
    if _run(["tools/fetch_ai_capital_data.py"] + ds, log):
        print("Stock fetch failed; stopping so the dashboards keep last week's data.")
        return 1
    if _run(["tools/fetch_cooling_news.py"] + ds, log):
        print("News fetch failed; continuing without fresh headlines.")
    if rebuild and _run(["tools/build_cooling_outlook.py"], log):
        print("Outlook rebuild failed; the last good outlook stays live.")
    env = outlook.load_latest()
    stock_file = ROOT / ".tmp" / f"ai_capital_stock_data_{run_date.isoformat()}.json"
    import json
    stocks = json.loads(stock_file.read_text(encoding="utf-8")).get("stocks") if stock_file.exists() else {}
    universe = json.loads((ROOT / "tools" / "ai_capital_universe.json").read_text(encoding="utf-8"))
    path = snap.save_snapshot(snap.build_snapshot(universe, stocks, env, run_date), store.DATA_ROOT)
    print(f"Snapshot: {path}")
    rc = _run(["tools/generate_ai_capital_dashboard.py", "--public"] + ds, log)
    rc |= _run(["tools/generate_ai_capital_dashboard.py"] + ds, log)
    print("Summary: " + "; ".join(f"{cmd.split()[0]} → {code}" for cmd, code in log))
    return rc


if __name__ == "__main__":
    sys.exit(main())
