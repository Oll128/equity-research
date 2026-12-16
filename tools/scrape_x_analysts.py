"""
Scrape the X analyst handles for the AI Physical Capital "X Analysts Views" page.

Handles come from tools/ai_capital_universe.json -> ingest.x_analysts.
One SocialData search per handle per <=7-day chunk; tweets are bucketed by
UTC day and merged (by tweet id) into the persistent day files:

    data/ai_capital/x_analysts/tweets/<YYYY-MM-DD>.json
      {date, handles: {h: {fetch_success, error, fetched_at}}, tweets: [...]}

A failed handle is recorded, never fatal. scrape_user_tweets.py is left
untouched (other workflows depend on its behaviour); its pure helpers are reused.

Usage:
    python tools/scrape_x_analysts.py                         # yesterday (UTC)
    python tools/scrape_x_analysts.py --date 2026-10-19
    python tools/scrape_x_analysts.py --since 2026-09-20 --until 2026-10-19
    python tools/scrape_x_analysts.py --since ... --until ... --dry-run   # queries only
"""

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _ai_capital_store as store  # noqa: E402
from scrape_user_tweets import (_parse_tweet_time, calculate_engagement,  # noqa: E402
                                extract_images, strip_media_urls)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UNIVERSE_PATH = PROJECT_ROOT / "tools" / "ai_capital_universe.json"
SEARCH_ENDPOINT = "https://api.socialdata.tools/twitter/search"
CHUNK_DAYS = 7
DEFAULT_MAX_PAGES = 40


def tweets_dir(root=store.DATA_ROOT):
    return Path(root) / "x_analysts" / "tweets"


def load_handles():
    universe = json.loads(UNIVERSE_PATH.read_text(encoding="utf-8"))
    return list(universe.get("ingest", {}).get("x_analysts", []))


def chunk_windows(since, until, size=CHUNK_DAYS):
    """Inclusive [since, until] split into inclusive windows of at most `size` days."""
    out, start = [], since
    while start <= until:
        end = min(start + timedelta(days=size - 1), until)
        out.append((start, end))
        start = end + timedelta(days=1)
    return out


def build_query(handle, start, end):
    # SocialData `until:` is exclusive.
    return (f"from:{handle} -is:retweet "
            f"since:{start.isoformat()} until:{(end + timedelta(days=1)).isoformat()}")


def search(query, api_key, max_pages=DEFAULT_MAX_PAGES, http=requests):
    """Return (raw tweets, truncated flag). Raises RuntimeError on a non-200."""
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    params = {"query": query, "type": "Latest"}
    out, cursor = [], None
    for _ in range(max_pages):
        if cursor:
            params["cursor"] = cursor
        resp = http.get(SEARCH_ENDPOINT, headers=headers, params=params, timeout=60)
        if resp.status_code != 200:
            hint = {401: "invalid API key", 402: "insufficient SocialData credits",
                    429: "rate limited"}.get(resp.status_code, "")
            raise RuntimeError(f"SocialData {resp.status_code} {hint}: {resp.text[:200]}".strip())
        data = resp.json()
        tweets = data.get("tweets", [])
        if not tweets:
            return out, False
        out.extend(tweets)
        cursor = data.get("next_cursor")
        if not cursor:
            return out, False
    return out, True


def _quoted(t):
    q = t.get("quoted_status") or None
    if not q:
        return None
    qsn = (q.get("user") or {}).get("screen_name", "")
    qid = q.get("id_str", "")
    return {"id": qid, "username": qsn,
            "text": q.get("full_text", "") or q.get("text", ""),
            "url": f"https://x.com/{qsn}/status/{qid}" if qid and qsn else ""}


def normalize(t):
    user = t.get("user") or {}
    sn = user.get("screen_name", "unknown")
    tid = t.get("id_str", "") or str(t.get("id", ""))
    images = extract_images(t)
    text = t.get("full_text", "") or t.get("text", "")
    if images:
        text = strip_media_urls(text, t)
    reply_to = t.get("in_reply_to_status_id_str")
    return {
        "id": tid,
        "username": sn,
        "name": user.get("name", ""),
        "text": text,
        "created_at": t.get("tweet_created_at", ""),
        "url": f"https://x.com/{sn}/status/{tid}",
        "likes": t.get("favorite_count", 0) or 0,
        "retweets": t.get("retweet_count", 0) or 0,
        "replies": t.get("reply_count", 0) or 0,
        "views": t.get("views_count", 0) or 0,
        "engagement_score": calculate_engagement(t),
        "images": images,
        "conversation_id": t.get("conversation_id_str", ""),
        "is_reply": bool(reply_to),
        "in_reply_to_status_id": reply_to or "",
        "in_reply_to_screen_name": t.get("in_reply_to_screen_name") or "",
        "quoted": _quoted(t),
    }


def utc_day(tweet):
    ts = _parse_tweet_time(tweet.get("created_at", ""))
    return ts.astimezone(timezone.utc).date() if ts else None


def _day_path(day, root):
    return tweets_dir(root) / f"{day.isoformat()}.json"


def load_day(day, root=store.DATA_ROOT):
    path = _day_path(day, root)
    if not path.exists():
        return {"date": day.isoformat(), "handles": {}, "tweets": []}
    return json.loads(path.read_text(encoding="utf-8"))


def merge_day(existing, new_tweets, handle_status):
    """Merge by tweet id; newer fetch wins (fresher engagement metrics)."""
    by_id = {t["id"]: t for t in existing.get("tweets", [])}
    for t in new_tweets:
        by_id[t["id"]] = t
    handles = dict(existing.get("handles", {}))
    handles.update(handle_status)
    tweets = sorted(by_id.values(), key=lambda t: t.get("created_at", ""))
    return {"date": existing["date"], "handles": handles, "tweets": tweets}


def scrape(handles, since, until, api_key, root=store.DATA_ROOT, max_pages=DEFAULT_MAX_PAGES,
           http=requests, log=print):
    """Fetch every handle over [since, until]; write one file per UTC day. Returns a summary."""
    days = [since + timedelta(days=i) for i in range((until - since).days + 1)]
    buckets = {d: [] for d in days}
    status = {d: {} for d in days}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    requests_made = 0
    for handle in handles:
        for start, end in chunk_windows(since, until):
            window_days = [d for d in days if start <= d <= end]
            st = {"fetch_success": False, "error": None, "fetched_at": now}
            if not api_key:
                st["error"] = "SOCIALDATA_API_KEY missing"
            else:
                try:
                    raw, truncated = search(build_query(handle, start, end), api_key, max_pages, http)
                    requests_made += 1
                    st["fetch_success"] = True
                    if truncated:
                        st["error"] = f"page cap ({max_pages}) hit — window may be incomplete"
                        log(f"[warn] @{handle} {start}..{end}: {st['error']}")
                    for t in (normalize(x) for x in raw):
                        d = utc_day(t)
                        if d in buckets:
                            buckets[d].append(t)
                except Exception as exc:  # degrade, don't abort
                    st["error"] = str(exc)
                    log(f"[warn] @{handle} {start}..{end}: {exc}")
            for d in window_days:
                status[d][handle] = dict(st)
    counts = {}
    for d in days:
        merged = merge_day(load_day(d, root), buckets[d], status[d])
        store._write_json(_day_path(d, root), merged)
        counts[d.isoformat()] = len(merged["tweets"])
    return {"days": counts, "searches": requests_made}


def _parse_date(s):
    return datetime.strptime(s, "%Y-%m-%d").date()


def resolve_range(args, today=None):
    today = today or datetime.now(timezone.utc).date()
    if args.since or args.until:
        since = _parse_date(args.since) if args.since else _parse_date(args.until)
        until = _parse_date(args.until) if args.until else today - timedelta(days=1)
    else:
        since = until = _parse_date(args.date) if args.date else today - timedelta(days=1)
    if since > until:
        raise SystemExit("--since must be on or before --until")
    return since, until


def main(argv=None):
    p = argparse.ArgumentParser(description="Scrape X analyst handles into per-day files (SocialData).")
    p.add_argument("--date", help="One UTC day YYYY-MM-DD (default: yesterday)")
    p.add_argument("--since", help="Range start YYYY-MM-DD (inclusive)")
    p.add_argument("--until", help="Range end YYYY-MM-DD (inclusive; default yesterday)")
    p.add_argument("--handles", help="Comma-separated override of ingest.x_analysts")
    p.add_argument("--max-pages", type=int, default=DEFAULT_MAX_PAGES)
    p.add_argument("--dry-run", action="store_true", help="Print the planned queries; no API calls")
    args = p.parse_args(argv)
    since, until = resolve_range(args)
    handles = [h.strip().lstrip("@") for h in args.handles.split(",")] if args.handles else load_handles()
    if not handles:
        print("No handles: set ingest.x_analysts in tools/ai_capital_universe.json")
        return 1
    if args.dry_run:
        windows = chunk_windows(since, until)
        for h in handles:
            for s, e in windows:
                print(build_query(h, s, e))
        print(f"\n{len(handles) * len(windows)} searches (+ extra pages for busy accounts). No API calls made.")
        return 0
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    summary = scrape(handles, since, until, os.getenv("SOCIALDATA_API_KEY", "").strip(),
                     max_pages=args.max_pages)
    for d, n in summary["days"].items():
        print(f"{d}: {n} tweets")
    print(f"Searches: {summary['searches']} → {tweets_dir()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
