"""
Search Twitter/X for tweets matching a compound keyword query across an arbitrary
date range, then keep the top N by engagement. Uses the SocialData API.

Usage:
    python tools/scrape_keyword_tweets.py \
        --keywords "HIMS Eucalyptus" \
        --since 2026-02-01 --until 2026-03-31 \
        --top 20

Output: .tmp/tweets_<slug>_<run-date>.json where <slug> is derived from --keywords
(lowercased, non-alphanumerics → "_") unless --slug is passed.
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv

load_dotenv()

API_BASE = "https://api.socialdata.tools"
SEARCH_ENDPOINT = f"{API_BASE}/twitter/search"
MAX_PAGES = 20  # ≥20 pages × ~20 tweets = ≥400 raw, plenty of headroom for top-20.


def get_api_key():
    key = os.getenv("SOCIALDATA_API_KEY", "").strip()
    if not key:
        print("Error: SOCIALDATA_API_KEY is not set in .env")
        print("Sign up at https://socialdata.tools and add your API key to .env")
        sys.exit(1)
    return key


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "query"


def build_query(keywords, since, until):
    """Build a SocialData search query.

    SocialData accepts Twitter advanced-search syntax. Multiple bare terms are
    AND'd by default — we lean on that rather than the explicit AND operator,
    which Twitter's parser treats inconsistently.
    """
    return (
        f"{keywords} -is:retweet lang:en "
        f"since:{since} until:{until}"
    )


def search_tweets(query, api_key, max_pages=MAX_PAGES):
    """Paginate through results until cursor exhausts or max_pages hit."""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
    }
    params = {"query": query, "type": "Latest"}

    all_tweets = []
    cursor = None

    for page in range(max_pages):
        if cursor:
            params["cursor"] = cursor
        else:
            params.pop("cursor", None)

        resp = requests.get(SEARCH_ENDPOINT, headers=headers, params=params, timeout=60)

        if resp.status_code == 401:
            print("Error: Invalid API key. Check SOCIALDATA_API_KEY in .env")
            sys.exit(1)
        if resp.status_code == 402:
            print("Error: Insufficient credits on your SocialData account.")
            print("Top up at https://socialdata.tools")
            sys.exit(1)
        if resp.status_code == 429:
            print(f"Rate limited at page {page + 1}, sleeping 30s and retrying...")
            time.sleep(30)
            continue
        if resp.status_code != 200:
            print(f"Error: API returned status {resp.status_code}")
            print(resp.text[:500])
            sys.exit(1)

        data = resp.json()
        tweets = data.get("tweets", [])
        if not tweets:
            break
        all_tweets.extend(tweets)
        print(f"  page {page + 1}: +{len(tweets)} (cumulative {len(all_tweets)})")
        cursor = data.get("next_cursor")
        if not cursor:
            break

    return all_tweets


def calculate_engagement(tweet):
    likes = tweet.get("favorite_count", 0) or 0
    retweets = tweet.get("retweet_count", 0) or 0
    replies = tweet.get("reply_count", 0) or 0
    return likes + (retweets * 2) + replies


def extract_images(tweet):
    images = []
    media_list = (
        tweet.get("extended_entities", {}).get("media", [])
        or tweet.get("entities", {}).get("media", [])
    )
    for media in media_list:
        if media.get("type") == "photo":
            url = media.get("media_url_https") or media.get("media_url", "")
            if url:
                images.append(url)
    return images


def strip_media_urls(text, tweet):
    media_list = (
        tweet.get("extended_entities", {}).get("media", [])
        or tweet.get("entities", {}).get("media", [])
    )
    for media in media_list:
        tco_url = media.get("url", "")
        if tco_url:
            text = text.replace(tco_url, "").strip()
    return text


def format_and_rank(raw_tweets, top_n):
    seen_ids = set()
    formatted = []
    for t in raw_tweets:
        tid = t.get("id_str", "")
        if not tid or tid in seen_ids:
            continue
        seen_ids.add(tid)

        user = t.get("user", {})
        screen_name = user.get("screen_name", "unknown")
        images = extract_images(t)
        text = t.get("full_text", "")
        if images:
            text = strip_media_urls(text, t)
        formatted.append({
            "text": text,
            "username": screen_name,
            "user_display_name": user.get("name", ""),
            "user_avatar": user.get("profile_image_url_https", "") or "",
            "user_verified": bool(user.get("verified") or user.get("is_blue_verified")),
            "user_followers": user.get("followers_count", 0) or 0,
            "created_at": t.get("tweet_created_at", ""),
            "likes": t.get("favorite_count", 0) or 0,
            "retweets": t.get("retweet_count", 0) or 0,
            "replies": t.get("reply_count", 0) or 0,
            "quotes": t.get("quote_count", 0) or 0,
            "views": t.get("views_count", 0) or 0,
            "engagement_score": calculate_engagement(t),
            "url": f"https://x.com/{screen_name}/status/{tid}",
            "images": images,
        })

    formatted.sort(key=lambda x: x["engagement_score"], reverse=True)
    top = formatted[:top_n]
    for i, tw in enumerate(top, start=1):
        tw["rank"] = i
    return top


def parse_date(s, label):
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        print(f"Error: --{label} must be YYYY-MM-DD, got {s!r}")
        sys.exit(1)


def main(keywords, since, until, top_n, slug, out_path):
    parse_date(since, "since")
    parse_date(until, "until")

    api_key = get_api_key()
    query = build_query(keywords, since, until)
    print(f"Query: {query}")

    raw = search_tweets(query, api_key)
    print(f"\nRaw tweets fetched: {len(raw)}")

    top = format_and_rank(raw, top_n)
    print(f"Top {len(top)} after dedup + engagement rank")

    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if not slug:
        slug = slugify(keywords)
    if not out_path:
        tmp_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".tmp")
        os.makedirs(tmp_dir, exist_ok=True)
        out_path = os.path.join(tmp_dir, f"tweets_{slug}_{fetched_at}.json")

    payload = {
        "query": keywords,
        "search_query_full": query,
        "since": since,
        "until": until,
        "fetched_at": fetched_at,
        "raw_count": len(raw),
        "top_n": top_n,
        "tweets": top,
    }

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    print(f"\nSaved to {out_path}")
    return out_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Search Twitter for compound-keyword tweets across a date range.")
    parser.add_argument("--keywords", required=True,
                        help='Search terms, e.g. "HIMS Eucalyptus" (multiple words AND-ed)')
    parser.add_argument("--since", required=True, help="Start date YYYY-MM-DD (inclusive)")
    parser.add_argument("--until", required=True, help="End date YYYY-MM-DD (exclusive)")
    parser.add_argument("--top", type=int, default=20, help="Number of top tweets to keep (default 20)")
    parser.add_argument("--slug", default=None, help="Filename slug (default: derived from --keywords)")
    parser.add_argument("--out", default=None, help="Output path (default: .tmp/tweets_<slug>_<date>.json)")
    args = parser.parse_args()

    main(args.keywords, args.since, args.until, args.top, args.slug, args.out)
